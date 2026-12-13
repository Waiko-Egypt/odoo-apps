from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MaintenanceRequest(models.Model):
    _inherit = "maintenance.request"

    waiko_part_line_ids = fields.One2many(
        "waiko.maintenance.part.line", "request_id", string="Spare parts"
    )
    waiko_before_photo_ids = fields.Many2many(
        "ir.attachment", "waiko_maintenance_before_photo_rel",
        "request_id", "attachment_id", string="Before repair photos",
    )
    waiko_after_photo_ids = fields.Many2many(
        "ir.attachment", "waiko_maintenance_after_photo_rel",
        "request_id", "attachment_id", string="After repair photos",
    )
    waiko_preventive_schedule_id = fields.Many2one(
        "waiko.maintenance.preventive.schedule", check_company=True, copy=False
    )


class WaikoMaintenancePartLine(models.Model):
    _name = "waiko.maintenance.part.line"
    _description = "Maintenance spare part consumption"
    _check_company_auto = True
    _order = "request_id, id"

    request_id = fields.Many2one(
        "maintenance.request", required=True, ondelete="cascade", check_company=True, index=True
    )
    company_id = fields.Many2one(related="request_id.company_id", store=True, index=True)
    product_id = fields.Many2one("product.product", required=True, check_company=True)
    quantity = fields.Float(required=True, default=1.0, digits="Product Unit of Measure")
    uom_id = fields.Many2one(related="product_id.uom_id", store=True)
    source_location_id = fields.Many2one(
        "stock.location", required=True, check_company=True,
        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id)]",
    )
    destination_location_id = fields.Many2one(
        "stock.location", required=True, check_company=True,
        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id)]",
    )
    picking_id = fields.Many2one("stock.picking", readonly=True, check_company=True)
    note = fields.Char()

    @api.constrains("quantity", "source_location_id", "destination_location_id")
    def _check_part_line(self):
        for line in self:
            if line.quantity <= 0:
                raise ValidationError(_("Spare part quantity must be positive."))
            if line.source_location_id == line.destination_location_id:
                raise ValidationError(_("Source and destination locations must be different."))

    def action_create_consumption_picking(self):
        if not self.env.user.has_group("stock.group_stock_user"):
            raise UserError(_("Inventory access is required to create a parts transfer."))
        Picking = self.env["stock.picking"]
        for line in self:
            if line.picking_id:
                raise UserError(_("A transfer already exists for this spare part line."))
            warehouse = self.env["stock.warehouse"].search(
                [("company_id", "=", line.company_id.id)], limit=1
            )
            if not warehouse:
                raise UserError(_("No warehouse is configured for the maintenance company."))
            picking = Picking.create({
                "picking_type_id": warehouse.int_type_id.id,
                "location_id": line.source_location_id.id,
                "location_dest_id": line.destination_location_id.id,
                "company_id": line.company_id.id,
                "origin": line.request_id.display_name,
            })
            self.env["stock.move"].create({
                "name": line.product_id.display_name,
                "product_id": line.product_id.id,
                "product_uom": line.uom_id.id,
                "product_uom_qty": line.quantity,
                "location_id": line.source_location_id.id,
                "location_dest_id": line.destination_location_id.id,
                "picking_id": picking.id,
                "company_id": line.company_id.id,
            })
            picking.action_confirm()
            picking.action_assign()
            line.picking_id = picking
        return True


class WaikoMaintenancePreventiveSchedule(models.Model):
    _name = "waiko.maintenance.preventive.schedule"
    _description = "Preventive maintenance schedule"
    _check_company_auto = True
    _order = "next_date, id"

    name = fields.Char(required=True)
    equipment_id = fields.Many2one(
        "maintenance.equipment", required=True, check_company=True, index=True
    )
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    interval_days = fields.Integer(required=True, default=90)
    next_date = fields.Date(required=True, index=True)
    last_request_id = fields.Many2one("maintenance.request", readonly=True, check_company=True)
    active = fields.Boolean(default=True)
    note = fields.Text()

    @api.constrains("interval_days")
    def _check_interval(self):
        for schedule in self:
            if schedule.interval_days <= 0:
                raise ValidationError(_("Preventive interval must be positive."))

    @api.model
    def _cron_create_due_requests(self):
        today = fields.Date.context_today(self)
        schedules = self.search([
            ("active", "=", True), ("next_date", "<=", today),
        ])
        for schedule in schedules:
            values = {
                "name": _("%s - Preventive maintenance") % schedule.equipment_id.display_name,
                "equipment_id": schedule.equipment_id.id,
                "maintenance_type": "preventive",
                "company_id": schedule.company_id.id,
                "schedule_date": schedule.next_date,
                "waiko_preventive_schedule_id": schedule.id,
            }
            request = self.env["maintenance.request"].with_company(
                schedule.company_id
            ).create(values)
            schedule.write({
                "last_request_id": request.id,
                "next_date": fields.Date.add(schedule.next_date, days=schedule.interval_days),
            })
        return True
