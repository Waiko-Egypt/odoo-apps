from urllib.parse import quote

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class CrmLead(models.Model):
    _inherit = "crm.lead"

    waiko_business_card_attachment_id = fields.Many2one("ir.attachment", string="Business card image")
    waiko_business_card_text = fields.Text(string="Scanned business card text")
    waiko_enrichment_state = fields.Selection(
        [("none", "Not enriched"), ("pending", "Pending"), ("done", "Enriched"), ("failed", "Failed")],
        default="none",
        copy=False,
    )
    waiko_enrichment_data = fields.Text(string="Enrichment metadata", copy=False)
    waiko_enriched_at = fields.Datetime(copy=False)


class ResPartner(models.Model):
    _inherit = "res.partner"

    waiko_business_card_attachment_id = fields.Many2one("ir.attachment", string="Business card image")
    waiko_business_card_text = fields.Text(string="Scanned business card text")
    waiko_enrichment_data = fields.Text(string="Enrichment metadata", copy=False)
    waiko_enriched_at = fields.Datetime(copy=False)


class WaikoSaleApprovalRule(models.Model):
    _name = "waiko.sale.approval.rule"
    _description = "Sales discount approval rule"
    _check_company_auto = True
    _order = "discount_threshold, name"

    name = fields.Char(required=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    discount_threshold = fields.Float(required=True, default=10)
    approver_id = fields.Many2one("res.users")
    active = fields.Boolean(default=True)

    @api.constrains("discount_threshold")
    def _check_discount_threshold(self):
        for rule in self:
            if not 0 <= rule.discount_threshold <= 100:
                raise ValidationError(_("Discount threshold must be between 0 and 100."))


class WaikoSaleDiscountApproval(models.Model):
    _name = "waiko.sale.discount.approval"
    _description = "Sales discount approval request"
    _check_company_auto = True
    _order = "request_date desc, id desc"

    name = fields.Char(required=True)
    order_id = fields.Many2one("sale.order", required=True, check_company=True, index=True)
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company, index=True
    )
    requester_id = fields.Many2one("res.users", required=True, default=lambda self: self.env.user)
    approver_id = fields.Many2one("res.users")
    request_date = fields.Datetime(required=True, default=fields.Datetime.now, index=True)
    approval_date = fields.Datetime()
    discount_percent = fields.Float(required=True)
    state = fields.Selection(
        [("requested", "Requested"), ("approved", "Approved"), ("rejected", "Rejected")],
        required=True, default="requested", index=True,
    )
    note = fields.Text()

    def action_approve(self):
        if not self.env.user.has_group("sales_team.group_sale_manager"):
            raise UserError(_("Only a sales manager may approve a discount request."))
        for approval in self:
            if approval.state != "requested":
                raise UserError(_("Only pending discount requests can be approved."))
            approval.write({
                "state": "approved",
                "approver_id": self.env.user.id,
                "approval_date": fields.Datetime.now(),
            })
            approval.order_id.waiko_discount_approval_state = "approved"
        return True

    def action_reject(self):
        if not self.env.user.has_group("sales_team.group_sale_manager"):
            raise UserError(_("Only a sales manager may reject a discount request."))
        for approval in self:
            if approval.state != "requested":
                raise UserError(_("Only pending discount requests can be rejected."))
            approval.write({
                "state": "rejected",
                "approver_id": self.env.user.id,
                "approval_date": fields.Datetime.now(),
            })
            approval.order_id.waiko_discount_approval_state = "rejected"
        return True


class SaleOrder(models.Model):
    _inherit = "sale.order"

    waiko_discount_approval_state = fields.Selection(
        [("none", "Not required"), ("requested", "Approval requested"), ("approved", "Approved"), ("rejected", "Rejected")],
        default="none",
        copy=False,
        tracking=True,
    )
    waiko_discount_approval_ids = fields.One2many(
        "waiko.sale.discount.approval", "order_id", string="Discount approvals"
    )
    waiko_whatsapp_template = fields.Char(
        default="Hello {customer}, your quotation {order} totals {amount}."
    )

    def action_request_waiko_discount_approval(self):
        Approval = self.env["waiko.sale.discount.approval"]
        for order in self:
            discount = max(order.order_line.filtered(
                lambda line: not line.display_type
            ).mapped("discount") or [0.0])
            rule = self.env["waiko.sale.approval.rule"].search([
                ("company_id", "=", order.company_id.id),
                ("active", "=", True),
                ("discount_threshold", "<=", discount),
            ], order="discount_threshold desc", limit=1)
            if not rule:
                raise UserError(_("No active discount approval rule applies to this order."))
            if order.waiko_discount_approval_state == "approved":
                raise UserError(_("This order already has an approved discount request."))
            approval = Approval.create({
                "name": _("%s discount approval") % order.name,
                "order_id": order.id,
                "company_id": order.company_id.id,
                "approver_id": rule.approver_id.id or False,
                "discount_percent": discount,
            })
            order.waiko_discount_approval_state = "requested"
        return True

    def action_confirm(self):
        for order in self:
            discount = max(order.order_line.filtered(
                lambda line: not line.display_type
            ).mapped("discount") or [0.0])
            rule = self.env["waiko.sale.approval.rule"].search([
                ("company_id", "=", order.company_id.id),
                ("active", "=", True),
                ("discount_threshold", "<=", discount),
            ], limit=1)
            if rule and order.waiko_discount_approval_state != "approved":
                raise UserError(
                    _("Discounts of %(threshold)s%% or more require manager approval.")
                    % {"threshold": rule.discount_threshold}
                )
        return super().action_confirm()

    def waiko_whatsapp_share_link(self):
        self.ensure_one()
        phone = (self.partner_id.mobile or self.partner_id.phone or "").strip()
        digits = "".join(character for character in phone if character.isdigit())
        if not digits:
            raise UserError(_("The customer has no phone number for WhatsApp."))
        text = (self.waiko_whatsapp_template or "").format(
            customer=self.partner_id.name or "",
            order=self.name,
            amount=self.amount_total,
        )
        return "https://wa.me/%s?text=%s" % (digits, quote(text))


class WaikoCrmKpiService(models.AbstractModel):
    _name = "waiko.crm.kpi.service"
    _description = "OC ERP CRM and sales KPI service"

    @api.model
    def get_summary(self, date_from=False, date_to=False, company_id=False):
        self.env["waiko.oc.license"]._assert_active_subscription()
        company = self.env["res.company"].browse(company_id).exists() if company_id else self.env.company
        if not company or company not in self.env.companies:
            raise UserError(_("You cannot read KPIs for this company."))
        domain = [("company_id", "=", company.id)]
        if date_from:
            domain.append(("create_date", ">=", date_from))
        if date_to:
            domain.append(("create_date", "<=", date_to))
        Lead = self.env["crm.lead"]
        Sale = self.env["sale.order"]
        return {
            "company_id": company.id,
            "lead_count": Lead.search_count(domain + [("type", "=", "lead")]),
            "opportunity_count": Lead.search_count(domain + [("type", "=", "opportunity")]),
            "won_count": Lead.search_count(domain + [("type", "=", "opportunity"), ("probability", "=", 100)]),
            "quotation_count": Sale.search_count([
                ("company_id", "=", company.id), ("state", "in", ("draft", "sent"))
            ]),
            "confirmed_sales": Sale.search_count([
                ("company_id", "=", company.id), ("state", "in", ("sale", "done"))
            ]),
            "confirmed_revenue": sum(Sale.search([
                ("company_id", "=", company.id), ("state", "in", ("sale", "done"))
            ]).mapped("amount_total")),
        }
