from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


QUALITY_SELECTION = [
    ("pass", "Pass"),
    ("fail", "Fail"),
    ("hold", "Hold"),
]


class MrpProduction(models.Model):
    _inherit = "mrp.production"

    x_waiko_qc_status = fields.Selection(QUALITY_SELECTION, string="OC ERP quality status", copy=False, index=True)
    x_waiko_qc_notes = fields.Text(string="OC ERP quality notes", copy=False)


class MrpWorkorder(models.Model):
    _inherit = "mrp.workorder"

    x_waiko_qc_status = fields.Selection(QUALITY_SELECTION, string="OC ERP quality status", copy=False, index=True)
    x_waiko_qc_notes = fields.Text(string="OC ERP quality notes", copy=False)
    waiko_timer_ids = fields.One2many("waiko.mrp.workorder.timer", "workorder_id")

    def action_waiko_timer_start(self):
        self.ensure_one()
        if self.state in ("done", "cancel"):
            raise UserError(_("A timer cannot be started for a completed work order."))
        active = self.env["waiko.mrp.workorder.timer"].search_count([
            ("workorder_id", "=", self.id), ("user_id", "=", self.env.user.id),
            ("stop_time", "=", False),
        ])
        if active:
            raise UserError(_("You already have an active timer for this work order."))
        self.env["waiko.mrp.workorder.timer"].create({
            "workorder_id": self.id,
            "company_id": self.company_id.id,
        })
        return True


class MrpWorkcenter(models.Model):
    _inherit = "mrp.workcenter"

    waiko_availability = fields.Float(string="Availability (%)", default=100)
    waiko_performance = fields.Float(string="Performance (%)", default=100)
    waiko_quality = fields.Float(string="Quality (%)", default=100)
    waiko_oee_score = fields.Float(
        string="OEE (%)", compute="_compute_waiko_oee", store=True
    )

    @api.depends("waiko_availability", "waiko_performance", "waiko_quality")
    def _compute_waiko_oee(self):
        for center in self:
            center.waiko_oee_score = (
                center.waiko_availability
                * center.waiko_performance
                * center.waiko_quality
                / 10000.0
            )

    @api.constrains("waiko_availability", "waiko_performance", "waiko_quality")
    def _check_waiko_oee_inputs(self):
        for center in self:
            if any(value < 0 or value > 100 for value in (
                center.waiko_availability, center.waiko_performance, center.waiko_quality
            )):
                raise ValidationError(_("OEE factor values must be between 0 and 100."))


class WaikoMrpWorkorderTimer(models.Model):
    _name = "waiko.mrp.workorder.timer"
    _description = "Manufacturing work order timer"
    _check_company_auto = True
    _order = "start_time desc, id desc"

    workorder_id = fields.Many2one("mrp.workorder", required=True, check_company=True, index=True)
    production_id = fields.Many2one(related="workorder_id.production_id", store=True, index=True)
    workcenter_id = fields.Many2one(related="workorder_id.workcenter_id", store=True, index=True)
    company_id = fields.Many2one(related="workorder_id.company_id", store=True, index=True)
    user_id = fields.Many2one("res.users", required=True, default=lambda self: self.env.user, index=True)
    start_time = fields.Datetime(required=True, default=fields.Datetime.now, index=True)
    stop_time = fields.Datetime()
    duration_minutes = fields.Float(compute="_compute_duration")
    note = fields.Char()

    @api.depends("start_time", "stop_time")
    def _compute_duration(self):
        for timer in self:
            end = timer.stop_time or fields.Datetime.now()
            timer.duration_minutes = max(
                (end - timer.start_time).total_seconds() / 60.0, 0.0
            ) if timer.start_time else 0.0

    def action_stop(self):
        for timer in self:
            if timer.stop_time:
                raise UserError(_("This work order timer has already stopped."))
            timer.stop_time = fields.Datetime.now()
        return True


class WaikoMrpQualityCheck(models.Model):
    _name = "waiko.mrp.quality.check"
    _description = "Manufacturing quality inspection"
    _check_company_auto = True
    _order = "inspection_date desc, id desc"

    name = fields.Char(required=True, default=lambda self: _("Quality Inspection"))
    production_id = fields.Many2one("mrp.production", required=True, check_company=True, index=True)
    workorder_id = fields.Many2one("mrp.workorder", check_company=True, index=True)
    company_id = fields.Many2one(related="production_id.company_id", store=True, index=True)
    inspector_id = fields.Many2one("res.users", required=True, default=lambda self: self.env.user)
    inspection_date = fields.Datetime(required=True, default=fields.Datetime.now, index=True)
    disposition = fields.Selection(QUALITY_SELECTION, required=True, default="hold", index=True)
    notes = fields.Text()
    photo_attachment_ids = fields.Many2many(
        "ir.attachment", "waiko_mrp_quality_attachment_rel",
        "check_id", "attachment_id", string="Inspection photos",
    )

    def action_apply_to_order(self):
        for inspection in self:
            inspection.production_id.write({
                "x_waiko_qc_status": inspection.disposition,
                "x_waiko_qc_notes": inspection.notes or "",
            })
            if inspection.workorder_id:
                inspection.workorder_id.write({
                    "x_waiko_qc_status": inspection.disposition,
                    "x_waiko_qc_notes": inspection.notes or "",
                })
        return True
