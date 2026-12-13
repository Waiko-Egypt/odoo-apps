from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class ProductCategory(models.Model):
    _inherit = "product.category"

    waiko_require_lot_scan = fields.Boolean(string="Require lot scan on receipts/transfers")
    waiko_require_serial_scan = fields.Boolean(string="Require serial scan on receipts/transfers")


class ProductTemplate(models.Model):
    _inherit = "product.template"

    waiko_require_lot_scan = fields.Boolean(
        related="categ_id.waiko_require_lot_scan", readonly=False, store=True
    )
    waiko_require_serial_scan = fields.Boolean(
        related="categ_id.waiko_require_serial_scan", readonly=False, store=True
    )


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    @api.constrains("product_id", "lot_id", "picking_id")
    def _check_waiko_tracking_scan(self):
        for line in self:
            picking = line.picking_id
            if not picking or picking.picking_type_id.code not in ("incoming", "internal"):
                continue
            category = line.product_id.categ_id
            tracking = line.product_id.tracking
            required = (
                category.waiko_require_lot_scan if tracking == "lot"
                else category.waiko_require_serial_scan if tracking == "serial"
                else False
            )
            if required and not line.lot_id:
                raise ValidationError(
                    _("A lot or serial number must be scanned for %(product)s.")
                    % {"product": line.product_id.display_name}
                )


class StockScrap(models.Model):
    _inherit = "stock.scrap"

    waiko_reason = fields.Selection(
        [
            ("damage", "Damaged"),
            ("expired", "Expired"),
            ("quality", "Quality failure"),
            ("process", "Process loss"),
            ("other", "Other"),
        ],
        string="Scrap reason",
        index=True,
    )
    waiko_reason_note = fields.Char(string="Scrap reason details")


class WaikoStockCycleCount(models.Model):
    _name = "waiko.stock.cycle.count"
    _description = "Inventory cycle count session"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _check_company_auto = True
    _order = "count_date desc, id desc"

    name = fields.Char(required=True, tracking=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    location_id = fields.Many2one(
        "stock.location", required=True, check_company=True,
        domain="[('usage', '=', 'internal')]",
    )
    count_date = fields.Date(required=True, default=fields.Date.context_today, index=True)
    user_id = fields.Many2one("res.users", required=True, default=lambda self: self.env.user)
    state = fields.Selection(
        [("draft", "Draft"), ("in_progress", "In Progress"), ("done", "Done"), ("cancelled", "Cancelled")],
        required=True, default="draft", tracking=True, index=True,
    )
    line_ids = fields.One2many("waiko.stock.cycle.count.line", "session_id")

    def action_start(self):
        for session in self:
            if session.state != "draft":
                raise UserError(_("Only draft cycle counts can be started."))
            quants = self.env["stock.quant"].search([
                ("location_id", "child_of", session.location_id.id),
                ("company_id", "=", session.company_id.id),
                ("quantity", "!=", 0),
            ])
            self.env["waiko.stock.cycle.count.line"].create([
                {
                    "session_id": session.id,
                    "product_id": quant.product_id.id,
                    "lot_reference": quant.lot_id.name or "",
                    "quant_id": quant.id,
                    "expected_quantity": quant.quantity,
                }
                for quant in quants
            ])
            session.state = "in_progress"
        return True

    def action_validate(self):
        for session in self:
            if session.state != "in_progress":
                raise UserError(_("Only in-progress cycle counts can be validated."))
            missing = session.line_ids.filtered(lambda line: not line.counted)
            if missing:
                raise UserError(_("Enter a counted quantity for every cycle-count line."))
            for line in session.line_ids:
                quant = line.quant_id
                if quant:
                    quant.inventory_quantity = line.counted_quantity
                    quant.action_apply_inventory()
            session.state = "done"
        return True

    def action_cancel(self):
        self.filtered(lambda session: session.state in ("draft", "in_progress")).write(
            {"state": "cancelled"}
        )
        return True


class WaikoStockCycleCountLine(models.Model):
    _name = "waiko.stock.cycle.count.line"
    _description = "Inventory cycle count line"
    _check_company_auto = True
    _order = "product_id, id"

    session_id = fields.Many2one(
        "waiko.stock.cycle.count", required=True, ondelete="cascade", check_company=True, index=True
    )
    company_id = fields.Many2one(related="session_id.company_id", store=True, index=True)
    product_id = fields.Many2one("product.product", required=True, check_company=True, index=True)
    lot_reference = fields.Char()
    quant_id = fields.Many2one("stock.quant", check_company=True)
    expected_quantity = fields.Float(digits="Product Unit of Measure")
    counted_quantity = fields.Float(digits="Product Unit of Measure")
    counted = fields.Boolean(default=False)
    difference = fields.Float(compute="_compute_difference", digits="Product Unit of Measure")

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            if "counted_quantity" in values:
                values.setdefault("counted", True)
        return super().create(vals_list)

    def write(self, values):
        if "counted_quantity" in values:
            values = dict(values, counted=True)
        return super().write(values)

    @api.depends("expected_quantity", "counted_quantity", "counted")
    def _compute_difference(self):
        for line in self:
            line.difference = line.counted_quantity - line.expected_quantity if line.counted else 0.0


class WaikoStockExpiryAlert(models.Model):
    _name = "waiko.stock.expiry.alert"
    _description = "Product and lot expiry alert rule"
    _check_company_auto = True
    _order = "name"

    name = fields.Char(required=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    product_id = fields.Many2one("product.product", check_company=True)
    days_before_expiry = fields.Integer(required=True, default=30)
    active = fields.Boolean(default=True)
    last_run = fields.Datetime(readonly=True)

    @api.constrains("days_before_expiry")
    def _check_days_before_expiry(self):
        for rule in self:
            if rule.days_before_expiry < 0:
                raise ValidationError(_("Expiry alert lead time cannot be negative."))

    @api.model
    def _cron_scan_expiry(self):
        lot_model = (
            "stock.lot" if "stock.lot" in self.env.registry.models
            else "stock.production.lot" if "stock.production.lot" in self.env.registry.models
            else None
        )
        if not lot_model:
            return True
        Lot = self.env[lot_model]
        expiry_field = (
            "expiration_date" if "expiration_date" in Lot._fields
            else "alert_date" if "alert_date" in Lot._fields
            else None
        )
        if not expiry_field:
            return True
        Log = self.env["waiko.stock.expiry.alert.log"]
        today = fields.Date.context_today(self)
        for rule in self.search([("active", "=", True)]):
            cutoff = fields.Date.add(today, days=rule.days_before_expiry)
            domain = [
                (expiry_field, "!=", False),
                (expiry_field, "<=", fields.Datetime.to_datetime(cutoff)),
            ]
            if "company_id" in Lot._fields:
                domain.append(("company_id", "=", rule.company_id.id))
            if rule.product_id:
                domain.append(("product_id", "=", rule.product_id.id))
            for lot in Lot.search(domain):
                expiry = getattr(lot, expiry_field)
                expiry_date = fields.Date.to_date(expiry)
                duplicate = Log.search_count([
                    ("rule_id", "=", rule.id),
                    ("lot_reference", "=", lot.display_name),
                    ("expiry_date", "=", expiry_date),
                ])
                if not duplicate:
                    Log.create({
                        "name": _("%(product)s expires %(date)s")
                        % {"product": lot.product_id.display_name, "date": expiry_date},
                        "rule_id": rule.id,
                        "company_id": rule.company_id.id,
                        "lot_reference": lot.display_name,
                        "product_id": lot.product_id.id,
                        "expiry_date": expiry_date,
                    })
            rule.last_run = fields.Datetime.now()
        return True


class WaikoStockExpiryAlertLog(models.Model):
    _name = "waiko.stock.expiry.alert.log"
    _description = "Lot expiry alert"
    _check_company_auto = True
    _order = "expiry_date, id"

    name = fields.Char(required=True)
    rule_id = fields.Many2one("waiko.stock.expiry.alert", required=True, ondelete="cascade", check_company=True)
    company_id = fields.Many2one("res.company", required=True, index=True)
    lot_reference = fields.Char(required=True, index=True)
    product_id = fields.Many2one("product.product", check_company=True)
    expiry_date = fields.Date(required=True, index=True)
    acknowledged = fields.Boolean(default=False)

    _sql_constraints = [
        ("rule_lot_expiry_unique", "unique(rule_id, lot_reference, expiry_date)", "This lot expiry alert already exists."),
    ]
