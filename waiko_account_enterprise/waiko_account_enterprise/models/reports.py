from odoo import _, api, fields, models
from odoo.exceptions import UserError


class WaikoAccountReportService(models.AbstractModel):
    _name = "waiko.account.report.service"
    _description = "OC ERP accounting report data service"

    @api.model
    def _company(self, company_id=False):
        company = self.env["res.company"].browse(company_id).exists() if company_id else self.env.company
        if not company or company not in self.env.companies:
            raise UserError(_("You cannot read reports for this company."))
        return company

    @api.model
    def _group_balances(self, company, date_from=False, date_to=False, account_types=False):
        domain = [
            ("company_id", "=", company.id),
            ("parent_state", "=", "posted"),
        ]
        if date_from:
            domain.append(("date", ">=", date_from))
        if date_to:
            domain.append(("date", "<=", date_to))
        if account_types:
            domain.append(("account_id.account_type", "in", account_types))
        groups = self.env["account.move.line"].read_group(
            domain,
            ["account_id", "debit:sum", "credit:sum", "balance:sum"],
            ["account_id"],
            lazy=False,
        )
        return [
            {
                "account_id": group["account_id"][0],
                "account_name": group["account_id"][1],
                "debit": group.get("debit", group.get("debit_sum", 0.0)),
                "credit": group.get("credit", group.get("credit_sum", 0.0)),
                "balance": group.get("balance", group.get("balance_sum", 0.0)),
            }
            for group in groups if group.get("account_id")
        ]

    @api.model
    def get_trial_balance(self, date_from=False, date_to=False, company_id=False):
        self.env["waiko.oc.license"]._assert_active_subscription()
        company = self._company(company_id)
        return self._group_balances(company, date_from, date_to)

    @api.model
    def get_profit_and_loss(self, date_from, date_to, company_id=False):
        self.env["waiko.oc.license"]._assert_active_subscription()
        company = self._company(company_id)
        return {
            "revenue": self._group_balances(
                company, date_from, date_to, ["income", "income_other"]
            ),
            "expenses": self._group_balances(
                company, date_from, date_to,
                ["expense", "expense_depreciation", "expense_direct_cost"],
            ),
        }

    @api.model
    def get_balance_sheet(self, as_of, company_id=False):
        self.env["waiko.oc.license"]._assert_active_subscription()
        company = self._company(company_id)
        types = [
            "asset_receivable", "asset_cash", "asset_current", "asset_non_current",
            "asset_prepayments", "liability_payable", "liability_credit_card",
            "liability_current", "liability_non_current", "equity", "equity_unaffected",
        ]
        return self._group_balances(company, date_to=as_of, account_types=types)

    @api.model
    def get_partner_aged_balance(self, as_of, kind="receivable", company_id=False):
        self.env["waiko.oc.license"]._assert_active_subscription()
        company = self._company(company_id)
        as_of = fields.Date.to_date(as_of)
        account_type = "asset_receivable" if kind == "receivable" else "liability_payable"
        lines = self.env["account.move.line"].search([
            ("company_id", "=", company.id),
            ("parent_state", "=", "posted"),
            ("account_id.account_type", "=", account_type),
            ("reconciled", "=", False),
            ("amount_residual", "!=", 0),
            ("date", "<=", as_of),
            ("partner_id", "!=", False),
        ])
        buckets = {}
        for line in lines:
            due_date = line.date_maturity or line.date
            days = (as_of - due_date).days
            bucket = "current" if days <= 0 else "1_30" if days <= 30 else "31_60" if days <= 60 else "61_90" if days <= 90 else "over_90"
            key = line.partner_id.id
            item = buckets.setdefault(key, {
                "partner_id": key,
                "partner_name": line.partner_id.display_name,
                "current": 0.0, "1_30": 0.0, "31_60": 0.0,
                "61_90": 0.0, "over_90": 0.0, "total": 0.0,
            })
            item[bucket] += line.amount_residual
            item["total"] += line.amount_residual
        return list(buckets.values())

    @api.model
    def get_vat_summary(self, date_from, date_to, company_id=False):
        self.env["waiko.oc.license"]._assert_active_subscription()
        company = self._company(company_id)
        groups = self.env["account.move.line"].read_group(
            [
                ("company_id", "=", company.id),
                ("parent_state", "=", "posted"),
                ("date", ">=", date_from),
                ("date", "<=", date_to),
                ("tax_line_id", "!=", False),
            ],
            ["tax_line_id", "balance:sum"],
            ["tax_line_id"],
            lazy=False,
        )
        return [
            {
                "tax_id": group["tax_line_id"][0],
                "tax_name": group["tax_line_id"][1],
                "balance": group.get("balance", group.get("balance_sum", 0.0)),
            }
            for group in groups if group.get("tax_line_id")
        ]
