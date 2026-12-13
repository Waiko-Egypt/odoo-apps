import json

from odoo import _, api, fields, models, release
from odoo.exceptions import UserError

from .license_utils import DEFAULT_LICENSE_SECRET, verify_trust_license


class ResCompany(models.Model):
    _inherit = "res.company"

    waiko_einvoice_provider = fields.Selection(
        [("none", "Not configured"), ("eta", "Egypt ETA"), ("zatca", "Saudi ZATCA")],
        default="none",
        string="Electronic invoice provider",
    )
    waiko_einvoice_tax_id = fields.Char(string="Electronic invoice tax ID")
    waiko_einvoice_qr_enabled = fields.Boolean(string="Include invoice QR")


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    waiko_oc_license_key = fields.Char(
        string="OC ERP commercial license key",
        config_parameter="waiko.oc.license_key",
        groups="base.group_system",
    )
    waiko_oc_license_secret = fields.Char(
        string="TRUST license signing secret override",
        config_parameter="waiko.oc.license_secret",
        groups="base.group_system",
    )
    waiko_oc_device_quota = fields.Integer(
        string="Licensed device quota",
        config_parameter="waiko.oc.device_quota",
        groups="base.group_system",
    )
    waiko_oc_user_quota = fields.Integer(
        string="Licensed user quota",
        config_parameter="waiko.oc.user_quota",
        groups="base.group_system",
    )
    waiko_pos_return_secret = fields.Char(
        string="POS supervisor secret",
        groups="base.group_system",
    )
    waiko_einvoice_provider = fields.Selection(
        related="company_id.waiko_einvoice_provider",
        readonly=False,
        groups="base.group_system",
    )
    waiko_einvoice_tax_id = fields.Char(
        related="company_id.waiko_einvoice_tax_id",
        readonly=False,
        groups="base.group_system",
    )
    waiko_einvoice_qr_enabled = fields.Boolean(
        related="company_id.waiko_einvoice_qr_enabled",
        readonly=False,
        groups="base.group_system",
    )

    @api.model
    def get_values(self):
        values = super().get_values()
        key = "waiko.pos.supervisor_secret.%s" % self.env.company.id
        values["waiko_pos_return_secret"] = self.env["ir.config_parameter"].sudo().get_param(key)
        return values

    def set_values(self):
        super().set_values()
        key = "waiko.pos.supervisor_secret.%s" % self.env.company.id
        self.env["ir.config_parameter"].sudo().set_param(
            key, self.waiko_pos_return_secret or ""
        )


class WaikoOcAuditLog(models.Model):
    _name = "waiko.oc.audit.log"
    _description = "OC ERP audit log"
    _inherit = ["mail.thread"]
    _order = "create_date desc, id desc"
    _check_company_auto = True

    name = fields.Char(required=True, tracking=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    user_id = fields.Many2one("res.users", required=True, default=lambda self: self.env.user)
    model_name = fields.Char(index=True)
    record_id = fields.Integer()
    action = fields.Char(required=True, index=True)
    details = fields.Text()
    event_date = fields.Datetime(required=True, default=fields.Datetime.now, index=True)


class WaikoOcBackupLog(models.Model):
    _name = "waiko.oc.backup.log"
    _description = "OC ERP backup metadata"
    _order = "backup_date desc, id desc"
    _check_company_auto = True

    name = fields.Char(required=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    backup_date = fields.Datetime(required=True, default=fields.Datetime.now, index=True)
    backup_type = fields.Selection(
        [("database", "Database"), ("filestore", "Filestore"), ("full", "Database and filestore")],
        required=True,
        default="full",
    )
    state = fields.Selection(
        [("scheduled", "Scheduled"), ("done", "Completed"), ("failed", "Failed")],
        required=True,
        default="scheduled",
        index=True,
    )
    location = fields.Char()
    size_bytes = fields.Integer()
    checksum = fields.Char()
    message = fields.Text()


class WaikoOcLicense(models.Model):
    _name = "waiko.oc.license"
    _description = "OC ERP license usage"
    _check_company_auto = True

    name = fields.Char(required=True, default="OC ERP License")
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    license_key = fields.Char(groups="base.group_system")
    device_quota = fields.Integer()
    user_quota = fields.Integer()
    active_user_count = fields.Integer(compute="_compute_active_user_count")
    active_device_count = fields.Integer(default=0)

    @api.model
    def _assert_active_subscription(self):
        parameters = self.env["ir.config_parameter"].sudo()
        key = parameters.get_param("waiko.oc.license_key", "")
        secret = parameters.get_param("waiko.oc.license_secret") or DEFAULT_LICENSE_SECRET
        server_url = parameters.get_param("web.base.url", "")
        try:
            payload = verify_trust_license(
                key,
                server_url,
                self.env.cr.dbname,
                secret=secret,
            )
        except ValueError as error:
            raise UserError(
                _("An active OC ERP subscription is required to use these extensions.")
            ) from error

        max_users = payload["maxUsers"]
        if max_users:
            active_users = self.env["res.users"].sudo().search_count([
                ("active", "=", True),
                ("share", "=", False),
            ])
            if active_users > max_users:
                raise UserError(
                    _("The active OC ERP subscription user allowance has been exceeded.")
                )
        return payload

    @api.depends("company_id")
    def _compute_active_user_count(self):
        for record in self:
            record.active_user_count = self.env["res.users"].sudo().search_count(
                [("active", "=", True), ("share", "=", False), ("company_ids", "in", record.company_id.id)]
            )


class WaikoOcErpInfo(models.Model):
    _name = "waiko.oc.erp.info"
    _description = "OC ERP capability discovery"

    company_id = fields.Many2one("res.company", default=lambda self: self.env.company)

    @api.model
    def get_info(self):
        self.env["waiko.oc.license"]._assert_active_subscription()
        module_names = [
            "waiko_oc_base",
            "waiko_account_enterprise",
            "waiko_pos_enterprise",
            "waiko_hr_enterprise",
            "waiko_mrp_enterprise",
            "waiko_stock_enterprise",
            "waiko_crm_sales_enterprise",
            "waiko_maintenance_enterprise",
        ]
        modules = self.env["ir.module.module"].sudo().search(
            [("name", "in", module_names)]
        )
        states = {module.name: module.state for module in modules}
        return {
            "suite": "OC ERP for Odoo Community",
            "server_version": release.version,
            "company_id": self.env.company.id,
            "modules": {name: states.get(name, "uninstalled") for name in module_names},
        }

    @api.model
    def get_capabilities(self):
        info = self.get_info()
        return {
            "modules": info["modules"],
            "company_id": info["company_id"],
        }


_LICENSED_MODEL_PREFIXES = (
    "waiko.account.",
    "waiko.crm.",
    "waiko.hr.",
    "waiko.maintenance.",
    "waiko.mrp.",
    "waiko.pos.",
    "waiko.sale.",
    "waiko.stock.",
)


class IrModelAccess(models.Model):
    _inherit = "ir.model.access"

    @api.model
    def check(self, model, mode="read", raise_exception=True):
        if (
            isinstance(model, str)
            and model.startswith(_LICENSED_MODEL_PREFIXES)
            and not self.env.context.get("install_mode")
            and not self.env.context.get("module_uninstall")
        ):
            self.env["waiko.oc.license"]._assert_active_subscription()
        return super().check(model, mode, raise_exception)
