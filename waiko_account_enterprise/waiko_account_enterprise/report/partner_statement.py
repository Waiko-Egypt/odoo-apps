from odoo import api, models


class PartnerStatementReport(models.AbstractModel):
    _name = "report.waiko_account_enterprise.partner_statement"
    _description = "Bilingual partner statement report"

    @api.model
    def _get_report_values(self, docids, data=None):
        self.env["waiko.oc.license"]._assert_active_subscription()
        partners = self.env["res.partner"].browse(docids)
        date_from = (data or {}).get("date_from")
        date_to = (data or {}).get("date_to")
        company = self.env.company
        lines_by_partner = {}
        for partner in partners:
            domain = [
                ("company_id", "=", company.id),
                ("partner_id", "=", partner.id),
                ("parent_state", "=", "posted"),
            ]
            if date_from:
                domain.append(("date", ">=", date_from))
            if date_to:
                domain.append(("date", "<=", date_to))
            lines_by_partner[partner.id] = self.env["account.move.line"].search(
                domain, order="date, id", limit=5000
            )
        return {
            "doc_ids": partners.ids,
            "doc_model": "res.partner",
            "docs": partners,
            "lines_by_partner": lines_by_partner,
            "date_from": date_from,
            "date_to": date_to,
            "company": company,
        }
