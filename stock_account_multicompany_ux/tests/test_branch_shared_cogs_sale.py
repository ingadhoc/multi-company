from unittest import SkipTest

from odoo import Command
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestBranchSharedCogsSale(TransactionCase):
    """Stock on the parent: the parent sells and delivers, the branch invoices.

    The invoice must take out of the stock valuation account what the delivery was worth.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # sale_stock links the invoice with its delivery and is not a dependency.
        if "sale_line_id" not in cls.env["stock.move"]._fields:
            raise SkipTest("sale_stock is not installed")

        cls.parent_company = cls.env["res.company"].create({"name": "Parent Co Sale"})
        cls.branch_company = cls.env["res.company"].create(
            {"name": "Branch Co Sale", "parent_id": cls.parent_company.id}
        )
        cls.env.user.company_ids = [Command.link(cls.parent_company.id), Command.link(cls.branch_company.id)]
        cls.env = cls.env(
            context=dict(cls.env.context, allowed_company_ids=[cls.parent_company.id, cls.branch_company.id])
        )
        cls.env["stock.warehouse"].search([("company_id", "=", cls.branch_company.id)]).active = False
        cls.warehouse = cls.env["stock.warehouse"].search([("company_id", "=", cls.parent_company.id)], limit=1)
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")

        cls.account_receivable = cls._create_account("ARSALE", "Receivable", "asset_receivable")
        cls.account_income = cls._create_account("INSALE", "Income", "income")
        cls.account_expense = cls._create_account("EXSALE", "Expense", "expense")
        cls.account_stock_valuation = cls._create_account("SVSALE", "Stock Valuation", "asset_current")
        cls.account_price_difference = cls._create_account("PDSALE", "Price Difference", "expense")
        cls.journal_sale = cls.env["account.journal"].create(
            {
                "name": "Sales",
                "code": "SASAL",
                "type": "sale",
                "company_id": cls.parent_company.id,
                "default_account_id": cls.account_income.id,
            }
        )
        cls.journal_stock = cls.env["account.journal"].create(
            {"name": "Stock", "code": "STSAL", "type": "general", "company_id": cls.parent_company.id}
        )
        cls.partner = cls.env["res.partner"].create({"name": "Customer Sale"})
        for company in (cls.parent_company, cls.branch_company):
            cls.partner.with_company(company).property_account_receivable_id = cls.account_receivable

    @classmethod
    def _create_account(cls, code, name, account_type):
        return cls.env["account.account"].create(
            {
                "code": code,
                "name": name,
                "account_type": account_type,
                "company_ids": [Command.link(cls.parent_company.id)],
            }
        )

    def _create_product(self, cost_method, cost=100.0, by_lot=False):
        categ = self.env["product.category"].create(
            {
                "name": "Shared %s" % cost_method,
                "property_cost_method": cost_method,
                "property_valuation": "real_time",
                "shared_to_branches": "parent_stock",
                "property_account_income_categ_id": self.account_income.id,
                "property_account_expense_categ_id": self.account_expense.id,
                "property_stock_valuation_account_id": self.account_stock_valuation.id,
                "property_stock_journal": self.journal_stock.id,
                "property_price_difference_account_id": self.account_price_difference.id,
            }
        )
        return self.env["product.product"].create(
            {
                "name": "Product %s" % cost_method,
                "is_storable": True,
                "categ_id": categ.id,
                "standard_price": cost,
                "invoice_policy": "order",
                "tracking": "lot" if by_lot else "none",
                "lot_valuated": by_lot,
            }
        )

    def _set_done(self, move, quantity, lot=None):
        if lot:
            move.move_line_ids.unlink()
            move.move_line_ids = [
                Command.create(
                    {
                        "product_id": move.product_id.id,
                        "lot_id": lot.id,
                        "quantity": quantity,
                        "location_id": move.location_id.id,
                        "location_dest_id": move.location_dest_id.id,
                        "company_id": move.company_id.id,
                    }
                )
            ]
        else:
            move.quantity = quantity
        move.picked = True
        move._action_done()

    def _receive(self, product, cost):
        """Receive 10 units on the parent; without a purchase they are valued at the current cost."""
        product.with_context(disable_auto_revaluation=True).standard_price = cost
        lot = self.env["stock.lot"]
        if product.tracking == "lot":
            lot = lot.create({"name": "L%d" % cost, "product_id": product.id})
        move = self.env["stock.move"].create(
            {
                "product_id": product.id,
                "product_uom_qty": 10.0,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.warehouse.lot_stock_id.id,
                "company_id": self.parent_company.id,
            }
        )
        move._action_confirm()
        self._set_done(move, 10.0, lot)
        return lot

    def _confirm_order(self, product, quantity):
        """Sale order of the parent, still to be delivered from its warehouse."""
        order = self.env["sale.order"].create(
            {
                "partner_id": self.partner.id,
                "company_id": self.parent_company.id,
                "warehouse_id": self.warehouse.id,
                "order_line": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "product_uom_qty": quantity,
                            "price_unit": 150.0,
                            "tax_ids": [Command.clear()],
                        }
                    )
                ],
            }
        )
        # The rules of sale_exception stop the confirmation without raising.
        if "ignore_exception" in order._fields:
            order.ignore_exception = True
        order.action_confirm()
        return order

    def _sell(self, product, quantity, delivered=None, lot=None):
        """Sale order of the parent, delivered from its warehouse. Return it with its delivery."""
        order = self._confirm_order(product, quantity)
        move = order.order_line.move_ids
        self._set_done(move, delivered or quantity, lot)
        return order, move

    def _invoice_on_branch(self, order, quantity=None, user=None):
        """Invoice the order and move the invoice to the branch, as the user does. `user` posts it."""
        invoice = order._create_invoices()
        invoice.invoice_date = "2026-01-15"
        if quantity:
            invoice.invoice_line_ids.quantity = quantity
        self.env["account.change.company"].create(
            {"move_id": invoice.id, "company_id": self.branch_company.id, "journal_id": self.journal_sale.id}
        ).change_company()
        self.assertEqual(invoice.company_id, self.branch_company)
        if user:
            self.env.invalidate_all()
            env = self.env(user=user, context={"allowed_company_ids": user.company_ids.ids})
            invoice.with_env(env).action_post()
        else:
            invoice.action_post()
        return invoice

    def _assert_cogs(self, invoice, amount):
        """The whole entry: `amount` out of stock and into expense, and nothing else."""
        balances = {}
        for line in invoice.line_ids.filtered(lambda line: line.display_type == "cogs"):
            balances[line.account_id.name] = balances.get(line.account_id.name, 0.0) + line.balance
        self.assertEqual(balances, {"Stock Valuation": -amount, "Expense": amount})

    def test_standard(self):
        """The branch's own cost is 0: the cost of goods sold is the parent's."""
        product = self._create_product("standard")
        self._receive(product, 100.0)
        self.assertEqual(product.with_company(self.branch_company).standard_price, 0.0)

        order, _delivery = self._sell(product, 4.0)

        self._assert_cogs(self._invoice_on_branch(order), 400.0)

    def test_average(self):
        product = self._create_product("average")
        self._receive(product, 100.0)

        order, delivery = self._sell(product, 4.0)

        self.assertEqual(delivery.value, 400.0)
        self._assert_cogs(self._invoice_on_branch(order), 400.0)

    def test_average_cost_changes_before_the_invoice(self):
        """Delivered at 100 and invoiced when the average is already higher: it stays at 100."""
        product = self._create_product("average")
        self._receive(product, 100.0)
        order, delivery = self._sell(product, 4.0)
        self._receive(product, 200.0)
        self.assertGreater(product.standard_price, 100.0)

        self.assertEqual(delivery.value, 400.0)
        self._assert_cogs(self._invoice_on_branch(order), 400.0)

    def test_fifo_with_two_costs(self):
        """The first units received, at 100, are the ones sold."""
        product = self._create_product("fifo")
        self._receive(product, 100.0)
        self._receive(product, 200.0)

        order, delivery = self._sell(product, 4.0)

        self.assertEqual(delivery.value, 400.0)
        self._assert_cogs(self._invoice_on_branch(order), 400.0)

    def test_fifo_by_lot(self):
        """The cost is the one of the lot sold, not the first one received."""
        product = self._create_product("fifo", by_lot=True)
        self._receive(product, 100.0)
        lot_200 = self._receive(product, 200.0)

        order, delivery = self._sell(product, 2.0, lot=lot_200)

        self.assertEqual(delivery.value, 400.0)
        self._assert_cogs(self._invoice_on_branch(order), 400.0)

    def test_partial_invoices_and_credit_note(self):
        """Deliver 10, invoice 4 and 6, and give 2 back: each entry takes its own units."""
        for cost_method in ("standard", "average", "fifo"):
            with self.subTest(cost_method):
                product = self._create_product(cost_method)
                self._receive(product, 100.0)
                order, _delivery = self._sell(product, 10.0)

                self._assert_cogs(self._invoice_on_branch(order, 4.0), 400.0)
                second = self._invoice_on_branch(order)
                self._assert_cogs(second, 600.0)

                refund = second._reverse_moves([{"invoice_date": "2026-01-16", "date": "2026-01-16"}])
                refund.invoice_line_ids.quantity = 2.0
                refund.action_post()
                self._assert_cogs(refund, -200.0)

    def test_invoice_more_than_delivered(self):
        """Invoice 10 with 4 delivered: the 10 go out at the cost of the ones delivered."""
        product = self._create_product("average")
        self._receive(product, 100.0)

        order, _delivery = self._sell(product, 10.0, delivered=4.0)

        self._assert_cogs(self._invoice_on_branch(order), 1000.0)

    def test_user_without_access_to_the_parent_posts(self):
        """The delivery belongs to the parent, that a branch-only user cannot read."""
        product = self._create_product("fifo")
        self._receive(product, 100.0)
        self._receive(product, 200.0)
        order, _delivery = self._sell(product, 4.0)
        user = new_test_user(
            self.env,
            login="branch_only_sale",
            groups="base.group_user,account.group_account_invoice,stock.group_stock_user",
            company_id=self.branch_company.id,
            company_ids=[Command.set(self.branch_company.ids)],
        )

        self._assert_cogs(self._invoice_on_branch(order, user=user), 400.0)

    def test_kit_with_two_components(self):
        """The kit costs what its components cost on the parent."""
        if "mrp.bom" not in self.env or "bom_line_id" not in self.env["stock.move"]._fields:
            self.skipTest("sale_mrp is not installed")
        for cost_method in ("standard", "average", "fifo"):
            with self.subTest(cost_method):
                kit = self._create_product(cost_method, cost=0.0)
                components = self._create_product(cost_method) | self._create_product(cost_method)
                for component, cost in zip(components, (100.0, 50.0)):
                    self._receive(component, cost)
                self.env["mrp.bom"].create(
                    {
                        "product_tmpl_id": kit.product_tmpl_id.id,
                        "type": "phantom",
                        "company_id": False,
                        "bom_line_ids": [
                            Command.create({"product_id": components[0].id, "product_qty": 2.0}),
                            Command.create({"product_id": components[1].id, "product_qty": 1.0}),
                        ],
                    }
                )
                order = self._confirm_order(kit, 2.0)
                for move in order.order_line.move_ids:
                    self._set_done(move, move.product_uom_qty)

                self._assert_cogs(self._invoice_on_branch(order), 500.0)

    def test_cost_drops_between_invoices(self):
        """Invoice 8 at 100 and, with the cost at 50, the other 2: the 10 end at 50 each."""
        product = self._create_product("standard")
        self._receive(product, 100.0)
        order = self._confirm_order(product, 10.0)
        self._assert_cogs(self._invoice_on_branch(order, 8.0), 800.0)

        product.standard_price = 50.0
        second = self._invoice_on_branch(order)
        self._assert_cogs(second, -300.0)

        refund = second._reverse_moves([{"invoice_date": "2026-01-16", "date": "2026-01-16"}])
        refund.action_post()
        self._assert_cogs(refund, 300.0)
