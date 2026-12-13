from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class WaikoAccountAssetCategory(models.Model):
    _name = "waiko.account.asset.category"
    _description = "Fixed asset category"
    _check_company_auto = True
    _order = "name"

    name = fields.Char(required=True, translate=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    journal_id = fields.Many2one(
        "account.journal", required=True, check_company=True,
        domain="[('type', '=', 'general'), ('company_id', '=', company_id)]",
    )
    asset_account_id = fields.Many2one(
        "account.account", required=True, check_company=True,
        domain="[('company_id', '=', company_id)]",
    )
    depreciation_account_id = fields.Many2one(
        "account.account", required=True, check_company=True,
        domain="[('company_id', '=', company_id)]",
    )
    expense_account_id = fields.Many2one(
        "account.account", required=True, check_company=True,
        domain="[('company_id', '=', company_id)]",
    )
    default_method = fields.Selection(
        [("linear", "Straight line")], required=True, default="linear"
    )
    default_period = fields.Selection(
        [("month", "Monthly"), ("year", "Yearly")], required=True, default="month"
    )
    default_duration_months = fields.Integer(required=True, default=60)

    @api.constrains("default_duration_months")
    def _check_duration(self):
        for record in self:
            if record.default_duration_months <= 0:
                raise ValidationError(_("The depreciation duration must be positive."))


class WaikoAccountAsset(models.Model):
    _name = "waiko.account.asset"
    _description = "Fixed asset"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _check_company_auto = True
    _order = "acquisition_date desc, id desc"

    name = fields.Char(required=True, tracking=True)
    category_id = fields.Many2one(
        "waiko.account.asset.category", required=True, check_company=True
    )
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    currency_id = fields.Many2one(related="company_id.currency_id", store=True)
    partner_id = fields.Many2one("res.partner", check_company=True)
    acquisition_date = fields.Date(required=True, default=fields.Date.context_today)
    gross_value = fields.Monetary(required=True, currency_field="currency_id")
    salvage_value = fields.Monetary(currency_field="currency_id", default=0.0)
    duration_months = fields.Integer(required=True, default=60)
    depreciation_period = fields.Selection(
        [("month", "Monthly"), ("year", "Yearly")], required=True, default="month"
    )
    state = fields.Selection(
        [("draft", "Draft"), ("running", "Running"), ("closed", "Closed"), ("cancelled", "Cancelled")],
        required=True, default="draft", tracking=True, index=True,
    )
    acquisition_move_id = fields.Many2one("account.move", readonly=True, check_company=True)
    depreciation_line_ids = fields.One2many(
        "waiko.account.asset.depreciation.line", "asset_id", string="Depreciation schedule"
    )
    depreciated_value = fields.Monetary(
        compute="_compute_depreciated_value", currency_field="currency_id", store=True
    )
    residual_value = fields.Monetary(
        compute="_compute_residual_value", currency_field="currency_id", store=True
    )

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            if values.get("state", "draft") != "draft" or values.get("acquisition_move_id"):
                raise UserError(_("Assets must be created in draft without a journal entry."))
        return super().create(vals_list)

    def write(self, values):
        if not self.env.context.get("waiko_asset_internal"):
            if "state" in values:
                raise UserError(_("Use the asset workflow buttons to change its state."))
            protected = {
                "category_id", "company_id", "acquisition_date", "gross_value",
                "salvage_value", "duration_months", "depreciation_period",
                "depreciation_line_ids", "acquisition_move_id",
            }
            if protected.intersection(values) and any(
                asset.state != "draft" or asset.acquisition_move_id for asset in self
            ):
                raise UserError(_("Posted or active assets cannot change their acquisition values."))
        return super().write(values)

    @api.depends("depreciation_line_ids.state", "depreciation_line_ids.amount")
    def _compute_depreciated_value(self):
        for asset in self:
            asset.depreciated_value = sum(
                line.amount for line in asset.depreciation_line_ids if line.state == "posted"
            )

    @api.depends("gross_value", "depreciated_value")
    def _compute_residual_value(self):
        for asset in self:
            asset.residual_value = max(asset.gross_value - asset.depreciated_value, 0.0)

    @api.constrains("gross_value", "salvage_value", "duration_months")
    def _check_asset_values(self):
        for asset in self:
            if asset.gross_value <= 0 or asset.duration_months <= 0:
                raise ValidationError(_("Asset value and duration must be positive."))
            if asset.salvage_value < 0 or asset.salvage_value >= asset.gross_value:
                raise ValidationError(_("Salvage value must be non-negative and lower than cost."))

    @api.onchange("category_id")
    def _onchange_category_id(self):
        if self.category_id:
            self.duration_months = self.category_id.default_duration_months
            self.depreciation_period = self.category_id.default_period

    def action_start_depreciation(self):
        for asset in self:
            if asset.state != "draft":
                raise UserError(_("Only draft assets can be activated."))
            asset._create_depreciation_schedule()
            asset.with_context(waiko_asset_internal=True).write({"state": "running"})
        return True

    def action_post_acquisition(self):
        for asset in self:
            if asset.state != "draft" or asset.acquisition_move_id:
                raise UserError(_("Acquisition can only be posted once for a draft asset."))
            payable_account = asset.partner_id.with_company(
                asset.company_id
            ).property_account_payable_id
            if not asset.partner_id or not payable_account:
                raise UserError(_("Set a vendor with a payable account before posting acquisition."))
            category = asset.category_id
            move = self.env["account.move"].with_company(asset.company_id).create({
                "move_type": "entry",
                "date": asset.acquisition_date,
                "journal_id": category.journal_id.id,
                "company_id": asset.company_id.id,
                "partner_id": asset.partner_id.id,
                "ref": _("%s acquisition") % asset.name,
                "line_ids": [
                    (0, 0, {
                        "name": asset.name,
                        "account_id": category.asset_account_id.id,
                        "debit": asset.gross_value,
                        "credit": 0.0,
                        "partner_id": asset.partner_id.id,
                    }),
                    (0, 0, {
                        "name": asset.name,
                        "account_id": payable_account.id,
                        "debit": 0.0,
                        "credit": asset.gross_value,
                        "partner_id": asset.partner_id.id,
                    }),
                ],
            })
            move.action_post()
            asset.with_context(waiko_asset_internal=True).write(
                {"acquisition_move_id": move.id}
            )
        return True

    def _create_depreciation_schedule(self):
        self.ensure_one()
        if self.depreciation_line_ids:
            raise UserError(_("A depreciation schedule already exists for this asset."))
        period_months = 12 if self.depreciation_period == "year" else 1
        period_count = max(1, (self.duration_months + period_months - 1) // period_months)
        depreciable = self.gross_value - self.salvage_value
        regular_amount = self.currency_id.round(depreciable / period_count)
        remaining = depreciable
        lines = []
        for index in range(period_count):
            date = fields.Date.to_date(self.acquisition_date) + relativedelta(
                months=period_months * (index + 1)
            )
            amount = remaining if index == period_count - 1 else min(regular_amount, remaining)
            remaining -= amount
            lines.append((0, 0, {"sequence": index + 1, "depreciation_date": date, "amount": amount}))
        self.write({"depreciation_line_ids": lines})

    def action_post_due_depreciation(self):
        for asset in self:
            if asset.state != "running":
                continue
            due_lines = asset.depreciation_line_ids.filtered(
                lambda line: line.state == "draft"
                and line.depreciation_date <= fields.Date.context_today(asset)
            )
            for line in due_lines:
                line.action_post()
            if asset.residual_value <= asset.currency_id.rounding:
                asset.with_context(waiko_asset_internal=True).write({"state": "closed"})
        return True

    def action_cancel(self):
        for asset in self:
            if asset.depreciation_line_ids.filtered(lambda line: line.state == "posted"):
                raise UserError(_("Posted depreciation entries must be reversed before cancellation."))
            if asset.acquisition_move_id and asset.acquisition_move_id.state == "posted":
                raise UserError(_("Reverse the posted acquisition entry before cancellation."))
            asset.with_context(waiko_asset_internal=True).write({"state": "cancelled"})
        return True

    @api.model
    def _cron_post_due_depreciation(self):
        assets = self.search([("state", "=", "running")])
        assets.action_post_due_depreciation()
        return True


class WaikoAccountAssetDepreciationLine(models.Model):
    _name = "waiko.account.asset.depreciation.line"
    _description = "Fixed asset depreciation line"
    _check_company_auto = True
    _order = "depreciation_date, sequence, id"

    asset_id = fields.Many2one(
        "waiko.account.asset", required=True, ondelete="cascade", check_company=True, index=True
    )
    company_id = fields.Many2one(
        related="asset_id.company_id", store=True, index=True, readonly=True
    )
    sequence = fields.Integer(required=True)
    depreciation_date = fields.Date(required=True, index=True)
    amount = fields.Monetary(required=True, currency_field="currency_id")
    currency_id = fields.Many2one(related="asset_id.currency_id", store=True)
    move_id = fields.Many2one("account.move", readonly=True, check_company=True)
    state = fields.Selection(
        [("draft", "Draft"), ("posted", "Posted")], required=True, default="draft", index=True
    )

    _sql_constraints = [
        ("asset_sequence_unique", "unique(asset_id, sequence)", "Depreciation sequence must be unique."),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.context.get("waiko_asset_internal") and any(
            values.get("state", "draft") != "draft" or values.get("move_id")
            for values in vals_list
        ):
            raise UserError(_("Depreciation lines must be created in draft."))
        return super().create(vals_list)

    def write(self, values):
        if not self.env.context.get("waiko_asset_internal"):
            if "state" in values or "move_id" in values:
                raise UserError(_("Use the depreciation posting action to update line status."))
            if any(line.state == "posted" for line in self) and {
                "asset_id", "sequence", "depreciation_date", "amount"
            }.intersection(values):
                raise UserError(_("Posted depreciation lines cannot be edited."))
        return super().write(values)

    def unlink(self):
        if any(line.state == "posted" for line in self):
            raise UserError(_("Posted depreciation lines cannot be deleted."))
        return super().unlink()

    def action_post(self):
        for line in self:
            line._post_one()
        return True

    def _post_one(self):
        self.ensure_one()
        if self.state != "draft":
            raise UserError(_("Only draft depreciation lines can be posted."))
        asset = self.asset_id
        category = asset.category_id
        if asset.state != "running":
            raise UserError(_("The asset must be active before depreciation can be posted."))
        if self.depreciation_date > fields.Date.context_today(self):
            raise UserError(_("The depreciation date has not been reached."))
        if self.amount <= 0 or not category.journal_id:
            raise UserError(_("A positive amount and a depreciation journal are required."))
        move = self.env["account.move"].with_company(asset.company_id).create({
            "move_type": "entry",
            "date": self.depreciation_date,
            "journal_id": category.journal_id.id,
            "company_id": asset.company_id.id,
            "ref": _("%s depreciation %s") % (asset.name, self.sequence),
            "line_ids": [
                (0, 0, {
                    "name": asset.name,
                    "account_id": category.expense_account_id.id,
                    "debit": self.amount,
                    "credit": 0.0,
                    "partner_id": asset.partner_id.id or False,
                }),
                (0, 0, {
                    "name": asset.name,
                    "account_id": category.depreciation_account_id.id,
                    "debit": 0.0,
                    "credit": self.amount,
                    "partner_id": asset.partner_id.id or False,
                }),
            ],
        })
        move.action_post()
        self.with_context(waiko_asset_internal=True).write(
            {"move_id": move.id, "state": "posted"}
        )
