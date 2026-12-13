import json

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class WaikoPosFloor(models.Model):
    _name = "waiko.pos.floor"
    _description = "POS restaurant floor"
    _check_company_auto = True
    _order = "sequence, name"

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    pos_config_id = fields.Many2one("pos.config", check_company=True)
    table_ids = fields.One2many("waiko.pos.table", "floor_id")
    active = fields.Boolean(default=True)


class WaikoPosTable(models.Model):
    _name = "waiko.pos.table"
    _description = "POS restaurant table"
    _check_company_auto = True
    _order = "floor_id, sequence, name"

    name = fields.Char(required=True)
    floor_id = fields.Many2one(
        "waiko.pos.floor", required=True, ondelete="cascade", check_company=True, index=True
    )
    company_id = fields.Many2one(
        related="floor_id.company_id", store=True, index=True, readonly=True
    )
    sequence = fields.Integer(default=10)
    seats = fields.Integer(default=4)
    active = fields.Boolean(default=True)
    pos_order_ids = fields.One2many("pos.order", "waiko_table_id")

    @api.constrains("seats")
    def _check_seats(self):
        for table in self:
            if table.seats < 1:
                raise ValidationError(_("A table must have at least one seat."))


class PosOrder(models.Model):
    _inherit = "pos.order"

    waiko_table_id = fields.Many2one("waiko.pos.table", check_company=True, index=True)
    waiko_split_group = fields.Char(index=True)


class WaikoPosSplitPayment(models.Model):
    _name = "waiko.pos.split.payment"
    _description = "POS split bill payment allocation"
    _check_company_auto = True
    _order = "id"

    order_id = fields.Many2one(
        "pos.order", required=True, ondelete="cascade", check_company=True, index=True
    )
    company_id = fields.Many2one(
        related="order_id.company_id", store=True, index=True, readonly=True
    )
    payment_method_id = fields.Many2one("pos.payment.method", check_company=True)
    amount = fields.Monetary(required=True, currency_field="currency_id")
    currency_id = fields.Many2one(related="order_id.currency_id", store=True)
    reference = fields.Char()

    @api.constrains("amount")
    def _check_amount(self):
        for allocation in self:
            if allocation.amount <= 0:
                raise ValidationError(_("A split payment amount must be positive."))


class WaikoPosReturnApproval(models.Model):
    _name = "waiko.pos.return.approval"
    _description = "POS return supervisor approval"
    _check_company_auto = True
    _order = "approved_at desc, id desc"

    name = fields.Char(required=True, default=lambda self: _("POS Return Approval"))
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    order_id = fields.Many2one("pos.order", required=True, check_company=True, index=True)
    supervisor_user_id = fields.Many2one("res.users", required=True)
    supervisor_name = fields.Char(required=True)
    method = fields.Selection(
        [
            ("badge_qr", "Supervisor Badge QR"),
            ("pin", "Supervisor PIN"),
            ("remote_otp", "Remote OTP"),
        ],
        required=True,
    )
    approved_at = fields.Datetime(required=True, default=fields.Datetime.now, index=True)
    challenge_reference = fields.Char()
    verification_note = fields.Text()

    @api.constrains("order_id", "company_id")
    def _check_order_company(self):
        for record in self:
            if record.order_id.company_id != record.company_id:
                raise ValidationError(_("The order and approval must belong to the same company."))


class WaikoPosReceiptTemplate(models.Model):
    _name = "waiko.pos.receipt.template"
    _description = "OC ERP receipt designer template"
    _check_company_auto = True
    _rec_name = "company_id"

    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    template = fields.Selection(
        [("classic", "Classic"), ("compact", "Compact"), ("detailed", "Detailed")],
        required=True,
        default="classic",
    )
    paper = fields.Selection(
        [("mm58", "58 mm"), ("mm80", "80 mm")], required=True, default="mm80"
    )
    company = fields.Char()
    header = fields.Char(default="RECEIPT")
    footer = fields.Char(default="Thank you for your business")
    vat = fields.Char()
    address = fields.Char()
    phone = fields.Char()
    cashier = fields.Char()
    show_logo = fields.Boolean(default=True)
    logo_height = fields.Float(default=48)
    show_tax = fields.Boolean(default=True)
    show_address = fields.Boolean(default=True)
    show_phone = fields.Boolean(default=True)
    show_cashier = fields.Boolean(default=True)
    show_discounts = fields.Boolean(default=True)
    show_qr = fields.Boolean(default=True)
    show_signature = fields.Boolean(default=False)
    template_json = fields.Text(compute="_compute_template_json")

    _sql_constraints = [
        ("company_receipt_template_unique", "unique(company_id)", "Only one receipt template is allowed per company."),
    ]

    @api.depends(
        "template", "paper", "company", "header", "footer", "vat", "address",
        "phone", "cashier", "show_logo", "logo_height", "show_tax",
        "show_address", "show_phone", "show_cashier", "show_discounts",
        "show_qr", "show_signature",
    )
    def _compute_template_json(self):
        for record in self:
            record.template_json = json.dumps(record._as_mobile_payload(), ensure_ascii=False)

    def _as_mobile_payload(self):
        self.ensure_one()
        return {
            "template": self.template,
            "paper": self.paper,
            "company": self.company or self.company_id.name,
            "header": self.header or "",
            "footer": self.footer or "",
            "vat": self.vat or "",
            "address": self.address or "",
            "phone": self.phone or "",
            "cashier": self.cashier or "",
            "show_logo": self.show_logo,
            "logo_height": self.logo_height,
            "show_tax": self.show_tax,
            "show_address": self.show_address,
            "show_phone": self.show_phone,
            "show_cashier": self.show_cashier,
            "show_discounts": self.show_discounts,
            "show_qr": self.show_qr,
            "show_signature": self.show_signature,
        }

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._sync_mobile_parameter()
        return records

    def write(self, vals):
        result = super().write(vals)
        self._sync_mobile_parameter()
        return result

    def _sync_mobile_parameter(self):
        parameters = self.env["ir.config_parameter"].sudo()
        for record in self:
            key = "waiko.receipt.template.%s" % record.company_id.id
            parameters.set_param(key, json.dumps(record._as_mobile_payload(), ensure_ascii=False))


class WaikoPosReturnApprovalLog(models.Model):
    _name = "waiko.pos.return.approval.log"
    _description = "POS return verification log"
    _check_company_auto = True
    _order = "create_date desc, id desc"

    name = fields.Char(required=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    order_id = fields.Many2one("pos.order", check_company=True, index=True)
    method = fields.Selection(
        [("badge_qr", "Supervisor Badge QR"), ("pin", "Supervisor PIN"), ("remote_otp", "Remote OTP")],
        required=True,
    )
    supervisor_user_id = fields.Many2one("res.users")
    verified = fields.Boolean(default=False, index=True)
    verification_date = fields.Datetime(default=fields.Datetime.now, index=True)
    details = fields.Text()
