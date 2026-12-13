import hashlib
import hmac
import math
import secrets
import time
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class HrEmployee(models.Model):
    _inherit = "hr.employee"

    waiko_device_id = fields.Char(copy=False, groups="hr.group_hr_user")


class HrAttendance(models.Model):
    _inherit = "hr.attendance"

    in_latitude = fields.Float(string="Check-in latitude", digits=(10, 7), copy=False)
    in_longitude = fields.Float(string="Check-in longitude", digits=(10, 7), copy=False)
    out_latitude = fields.Float(string="Check-out latitude", digits=(10, 7), copy=False)
    out_longitude = fields.Float(string="Check-out longitude", digits=(10, 7), copy=False)
    in_mode = fields.Selection(
        [
            ("kiosk", "Kiosk"),
            ("systray", "Systray"),
            ("manual", "Manual"),
            ("GPS+Selfie", "GPS + Selfie"),
            ("Dynamic QR Kiosk", "Dynamic QR Kiosk"),
            ("Static Branch QR", "Static Branch QR"),
        ],
        default="manual",
        copy=False,
    )
    out_mode = fields.Selection(
        [
            ("kiosk", "Kiosk"),
            ("systray", "Systray"),
            ("manual", "Manual"),
            ("GPS+Selfie", "GPS + Selfie"),
            ("Dynamic QR Kiosk", "Dynamic QR Kiosk"),
            ("Static Branch QR", "Static Branch QR"),
        ],
        default="manual",
        copy=False,
    )
    waiko_device_id = fields.Char(copy=False, index=True)
    waiko_selfie_attachment_id = fields.Many2one("ir.attachment", copy=False)
    waiko_geofence_id = fields.Many2one("waiko.hr.geofence")
    waiko_qr_verified = fields.Boolean(default=False, copy=False)
    waiko_in_distance_meters = fields.Float(copy=False)
    waiko_out_distance_meters = fields.Float(copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            employee = self.env["hr.employee"].browse(values.get("employee_id")).exists()
            if not employee:
                continue
            result = self._waiko_find_geofence(
                employee, values.get("in_latitude"), values.get("in_longitude")
            )
            if result:
                fence, distance = result
                values.update({
                    "waiko_geofence_id": fence.id,
                    "waiko_in_distance_meters": distance,
                })
        return super().create(vals_list)

    def write(self, values):
        if "check_out" not in values:
            return super().write(values)
        result = True
        for attendance in self:
            record_values = dict(values)
            geofence = attendance._waiko_find_geofence(
                attendance.employee_id,
                values.get("out_latitude"),
                values.get("out_longitude"),
            )
            if geofence:
                fence, distance = geofence
                record_values["waiko_geofence_id"] = fence.id
                record_values["waiko_out_distance_meters"] = distance
            result = super(HrAttendance, attendance).write(record_values) and result
        return result

    def _waiko_find_geofence(self, employee, latitude, longitude):
        fences = self.env["waiko.hr.geofence"].search([
            ("active", "=", True),
            ("company_id", "=", employee.company_id.id),
            "|", ("employee_ids", "=", False), ("employee_ids", "in", employee.id),
        ])
        if not fences:
            return False
        try:
            latitude = float(latitude)
            longitude = float(longitude)
        except (TypeError, ValueError):
            raise UserError(_("Attendance coordinates are required for a geofenced employee."))
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise UserError(_("Attendance coordinates are out of range."))
        for fence in fences:
            distance = self._waiko_haversine(
                latitude, longitude, fence.latitude, fence.longitude
            )
            if distance <= fence.radius_meters:
                return fence, distance
        raise UserError(_("Attendance is outside every assigned geofence."))

    @staticmethod
    def _waiko_haversine(latitude1, longitude1, latitude2, longitude2):
        earth_radius = 6371000.0
        lat1, lat2 = math.radians(latitude1), math.radians(latitude2)
        delta_lat = math.radians(latitude2 - latitude1)
        delta_lon = math.radians(longitude2 - longitude1)
        value = (
            math.sin(delta_lat / 2) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
        )
        value = min(max(value, 0.0), 1.0)
        return earth_radius * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


class WaikoHrGeofence(models.Model):
    _name = "waiko.hr.geofence"
    _description = "Employee attendance geofence"
    _check_company_auto = True
    _order = "name"

    name = fields.Char(required=True)
    branch_code = fields.Char(index=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    latitude = fields.Float(required=True, digits=(10, 7))
    longitude = fields.Float(required=True, digits=(10, 7))
    radius_meters = fields.Float(required=True, default=100)
    active = fields.Boolean(default=True)
    employee_ids = fields.Many2many("hr.employee", string="Allowed employees")

    @api.constrains("latitude", "longitude", "radius_meters")
    def _check_geofence(self):
        for fence in self:
            if not -90 <= fence.latitude <= 90 or not -180 <= fence.longitude <= 180:
                raise ValidationError(_("Geofence coordinates are out of range."))
            if fence.radius_meters <= 0:
                raise ValidationError(_("Geofence radius must be positive."))

    @api.model
    def _kiosk_secret(self):
        parameters = self.env["ir.config_parameter"].sudo()
        secret = parameters.get_param("waiko.hr.kiosk_qr_secret")
        if not secret:
            secret = secrets.token_urlsafe(48)
            parameters.set_param("waiko.hr.kiosk_qr_secret", secret)
        return secret.encode("utf-8")

    @api.model
    def generate_kiosk_token(self, geofence_id, timestamp=None):
        fence = self.browse(int(geofence_id)).exists()
        if not fence or not fence.active:
            raise UserError(_("The selected attendance location is unavailable."))
        bucket = int((timestamp or time.time()) // 15)
        payload = "%s:%s" % (fence.id, bucket)
        signature = hmac.new(self._kiosk_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return "%s:%s" % (payload, signature)

    @api.model
    def verify_kiosk_token(self, token, timestamp=None):
        parts = (token or "").split(":")
        if len(parts) != 3:
            return False
        try:
            fence_id, bucket = int(parts[0]), int(parts[1])
        except (TypeError, ValueError):
            return False
        now_bucket = int((timestamp or time.time()) // 15)
        if bucket not in (now_bucket, now_bucket - 1):
            return False
        fence = self.browse(fence_id).exists()
        if not fence or not fence.active:
            return False
        payload = "%s:%s" % (fence_id, bucket)
        expected = hmac.new(
            self._kiosk_secret(), payload.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(parts[2], expected)


class WaikoHrLoan(models.Model):
    _name = "waiko.hr.loan"
    _description = "Employee loan or advance"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _check_company_auto = True
    _order = "date desc, id desc"

    name = fields.Char(required=True, tracking=True)
    employee_id = fields.Many2one("hr.employee", required=True, check_company=True, index=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    currency_id = fields.Many2one(related="company_id.currency_id", store=True)
    date = fields.Date(required=True, default=fields.Date.context_today)
    amount = fields.Monetary(required=True, currency_field="currency_id")
    installment_count = fields.Integer(required=True, default=1)
    state = fields.Selection(
        [
            ("draft", "Draft"), ("submitted", "Submitted"),
            ("approved", "Approved"), ("rejected", "Rejected"), ("paid", "Paid"),
        ],
        required=True, default="draft", tracking=True, index=True,
    )
    installment_ids = fields.One2many("waiko.hr.loan.installment", "loan_id")
    note = fields.Text()

    @api.constrains("amount", "installment_count")
    def _check_loan(self):
        for loan in self:
            if loan.amount <= 0 or loan.installment_count <= 0:
                raise ValidationError(_("Loan amount and installment count must be positive."))

    def action_submit(self):
        for loan in self:
            if loan.state != "draft":
                raise UserError(_("Only draft loans can be submitted."))
            loan.state = "submitted"
        return True

    def action_approve(self):
        if not self.env.user.has_group("hr.group_hr_manager"):
            raise UserError(_("Only an HR manager may approve employee loans."))
        for loan in self:
            if loan.state != "submitted":
                raise UserError(_("Only submitted loans can be approved."))
            loan._create_installments()
            loan.state = "approved"
        return True

    def action_reject(self):
        if not self.env.user.has_group("hr.group_hr_manager"):
            raise UserError(_("Only an HR manager may reject employee loans."))
        self.filtered(lambda loan: loan.state == "submitted").write({"state": "rejected"})
        return True

    def _create_installments(self):
        self.ensure_one()
        if self.installment_ids:
            raise UserError(_("Installments have already been created."))
        per_installment = self.currency_id.round(self.amount / self.installment_count)
        remaining = self.amount
        date = fields.Date.to_date(self.date)
        values = []
        for index in range(self.installment_count):
            amount = remaining if index == self.installment_count - 1 else per_installment
            remaining -= amount
            values.append((0, 0, {
                "sequence": index + 1,
                "due_date": date.replace(day=1) + relativedelta(months=index + 1),
                "amount": amount,
            }))
        self.write({"installment_ids": values})


class WaikoHrLoanInstallment(models.Model):
    _name = "waiko.hr.loan.installment"
    _description = "Employee loan installment"
    _check_company_auto = True
    _order = "due_date, sequence"

    loan_id = fields.Many2one("waiko.hr.loan", required=True, ondelete="cascade", check_company=True, index=True)
    company_id = fields.Many2one(related="loan_id.company_id", store=True, index=True, readonly=True)
    sequence = fields.Integer(required=True)
    due_date = fields.Date(required=True, index=True)
    amount = fields.Monetary(required=True, currency_field="currency_id")
    currency_id = fields.Many2one(related="loan_id.currency_id", store=True)
    payslip_reference = fields.Char(help="Payroll payslip reference when recorded by an installed payroll application.")
    deducted_date = fields.Date()
    state = fields.Selection([("pending", "Pending"), ("deducted", "Deducted")], default="pending", required=True)

    def action_mark_deducted(self):
        self.write({"state": "deducted", "deducted_date": fields.Date.context_today(self)})
        return True


class WaikoHrDocument(models.Model):
    _name = "waiko.hr.document"
    _description = "Employee document expiry"
    _check_company_auto = True
    _order = "expiry_date, id"

    name = fields.Char(required=True)
    employee_id = fields.Many2one("hr.employee", required=True, check_company=True, index=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    document_type = fields.Selection(
        [
            ("id", "National ID"), ("passport", "Passport"),
            ("residency", "Residency permit"), ("contract", "Contract"),
        ],
        required=True,
    )
    document_number = fields.Char()
    issue_date = fields.Date()
    expiry_date = fields.Date(required=True, index=True)
    attachment_id = fields.Many2one("ir.attachment", check_company=True)
    alert_days = fields.Integer(default=30)
    active = fields.Boolean(default=True)
    alert_sent = fields.Boolean(default=False, copy=False)

    @api.constrains("issue_date", "expiry_date", "alert_days")
    def _check_dates(self):
        for record in self:
            if record.issue_date and record.expiry_date < record.issue_date:
                raise ValidationError(_("Expiry date cannot precede issue date."))
            if record.alert_days < 0 or record.alert_days > 365:
                raise ValidationError(_("Alert days must be between 0 and 365."))

    @api.model
    def _cron_notify_expiring_documents(self):
        today = fields.Date.context_today(self)
        documents = self.search([
            ("active", "=", True), ("alert_sent", "=", False),
            ("expiry_date", "<=", today + timedelta(days=365)),
        ])
        for document in documents:
            if document.expiry_date > today + timedelta(days=document.alert_days):
                continue
            document.employee_id.message_post(
                body=_("The %(document)s document expires on %(date)s.")
                % {"document": document.name, "date": document.expiry_date}
            )
            document.alert_sent = True
