from unittest import SkipTest

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestGroupCostClosing(TransactionCase):
    """The closing entry of each company with 'Unified cost': bought, billed, sold, invoiced and
    closed. It leaves the books at the company's own stock, at the group's cost."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if "purchase_line_id" not in cls.env["stock.move"]._fields:
            raise SkipTest("purchase_stock is not installed")
        cls.parent = cls.env["res.company"].create({"name": "Parent Co CLO"})
        cls.store = cls.env["res.company"].create({"name": "Store Co CLO", "parent_id": cls.parent.id})
        cls.companies = cls.parent + cls.store
        cls.env.user.company_ids = [Command.link(company.id) for company in cls.companies]
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=cls.companies.ids))
        cls.warehouse = {
            company: cls.env["stock.warehouse"].search([("company_id", "=", company.id)], limit=1)
            for company in cls.companies
        }
        for warehouse in cls.warehouse.values():
            warehouse.write({"delivery_steps": "ship_only", "reception_steps": "one_step"})

        def account(code, name, account_type):
            return cls.env["account.account"].create(
                {
                    "code": code,
                    "name": name,
                    "account_type": account_type,
                    "company_ids": [Command.link(cls.parent.id)],
                }
            )

        receivable = account("ARCLO", "Receivable", "asset_receivable")
        payable = account("APCLO", "Payable", "liability_payable")
        cls.income = account("INCLO", "Income", "income")
        cls.expense = account("EXCLO", "Expense", "expense")
        cls.variation = account("VACLO", "Stock Variation", "expense")
        cls.valuation = account("SVCLO", "Stock Valuation", "asset_current")
        cls.valuation.account_stock_variation_id = cls.variation
        journals = {
            journal_type: cls.env["account.journal"].create(
                {"name": journal_type, "code": code, "type": journal_type, "company_id": cls.parent.id}
            )
            for journal_type, code in (("sale", "SACLO"), ("purchase", "PUCLO"), ("general", "STCLO"))
        }
        journals["sale"].default_account_id = cls.income
        journals["purchase"].default_account_id = cls.expense
        cls.stock_journal = journals["general"]
        cls.partner = cls.env["res.partner"].create({"name": "Partner CLO"})
        for company in cls.companies:
            cls.partner.with_company(company).write(
                {"property_account_receivable_id": receivable.id, "property_account_payable_id": payable.id}
            )
            company.write(
                {"account_stock_valuation_id": cls.valuation.id, "account_stock_journal_id": cls.stock_journal.id}
            )

    def _create_product(self, cost_method, valuation):
        categ = self.env["product.category"].create({"name": f"{cost_method} {valuation} CLO"})
        for company in self.companies:
            categ.with_company(company).write(
                {
                    "property_account_income_categ_id": self.income.id,
                    "property_account_expense_categ_id": self.expense.id,
                    "property_stock_valuation_account_id": self.valuation.id,
                    "property_stock_journal": self.stock_journal.id,
                }
            )
        categ.with_company(self.parent).write(
            {
                "property_cost_method": cost_method,
                "property_valuation": valuation,
                "shared_to_branches": "group_cost",
            }
        )
        return self.env["product.product"].create(
            {"name": "Product CLO", "is_storable": True, "categ_id": categ.id, "invoice_policy": "order"}
        )

    def _done(self, moves):
        for move in moves:
            move.quantity = move.product_uom_qty
        moves.picked = True
        moves._action_done()

    def _buy(self, company, product, quantity, cost):
        order = (
            self.env["purchase.order"]
            .with_company(company)
            .create(
                {
                    "partner_id": self.partner.id,
                    "company_id": company.id,
                    "picking_type_id": self.warehouse[company].in_type_id.id,
                    "order_line": [
                        Command.create(
                            {
                                "product_id": product.id,
                                "product_qty": quantity,
                                "price_unit": cost,
                                "tax_ids": [Command.clear()],
                            }
                        )
                    ],
                }
            )
        )
        order.button_confirm()
        self._done(order.order_line.move_ids)
        order.action_create_invoice()
        order.invoice_ids.invoice_date = order.invoice_ids.date = self.env.cr.now().date()
        order.invoice_ids.invoice_line_ids.quantity = quantity
        order.invoice_ids.action_post()

    def _sell(self, company, product, quantity):
        order = (
            self.env["sale.order"]
            .with_company(company)
            .create(
                {
                    "partner_id": self.partner.id,
                    "company_id": company.id,
                    "warehouse_id": self.warehouse[company].id,
                    "order_line": [
                        Command.create(
                            {
                                "product_id": product.id,
                                "product_uom_qty": quantity,
                                "price_unit": 500.0,
                                "tax_ids": [Command.clear()],
                            }
                        )
                    ],
                }
            )
        )
        order.action_confirm()
        self._done(order.order_line.move_ids)
        order._create_invoices().action_post()

    def _close(self, company):
        """Post the closing of the company, alone: what it books on the valuation account."""
        self.env.invalidate_all()
        company = company.with_company(company).with_context(allowed_company_ids=company.ids)
        previous = company._get_last_closing_move()
        company.action_close_stock_valuation(auto_post=True, raise_error_if_closed=False)
        closing = company._get_last_closing_move()
        if closing == previous:
            return 0.0
        self.assertEqual(closing.state, "posted")
        self.assertEqual(closing.company_id, company)
        self.assertAlmostEqual(sum(closing.line_ids.mapped("balance")), 0.0)
        balances = closing.line_ids.filtered(lambda line: line.account_id == self.valuation).mapped("balance")
        return round(sum(balances), 2)

    def _books(self):
        return tuple(
            round(company.get_inventory_accounting_value().get(self.valuation, 0.0), 2) for company in self.companies
        )

    def _check_closings(self, cost_method, valuation, first, first_books, second, second_books):
        product = self._create_product(cost_method, valuation)
        self._buy(self.parent, product, 10, 100.0)
        self._buy(self.store, product, 10, 200.0)
        self._sell(self.parent, product, 4)
        self._sell(self.store, product, 4)
        self.assertEqual(tuple(self._close(company) for company in self.companies), first)
        self.assertEqual(self._books(), first_books)
        for company in self.companies:
            with self.assertRaisesRegex(UserError, "correctly closed"):
                company.with_context(allowed_company_ids=company.ids).action_close_stock_valuation()

        self._sell(self.store, product, 6)
        self.assertEqual(tuple(self._close(company) for company in self.companies), second)
        self.assertEqual(self._books(), second_books)

    def test_fifo_perpetual(self):
        """Books 600 and 1,600, stock 1,100 each. Then the store sells 2 at 100 and 4 at 200."""
        self._check_closings("fifo", "real_time", (500, -500), (1100, 1100), (100, -100), (1200, 0))

    def test_fifo_periodic(self):
        self._check_closings("fifo", "periodic", (1100, 1100), (1100, 1100), (100, -1100), (1200, 0))

    def test_average_perpetual(self):
        self._check_closings("average", "real_time", (500, -500), (900, 900), (0, 0), (900, 0))

    def test_average_periodic(self):
        self._check_closings("average", "periodic", (900, 900), (900, 900), (0, -900), (900, 0))
