from unittest.mock import patch

from odoo import Command
from odoo.addons.account.models.company import ResCompany as AccountCompany
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestBranchCogsSale(TransactionCase):
    """A branch with no warehouse sells and invoices what another company delivers.

    The invoice takes the value of the delivery out of stock, and the accounting value of the
    inventory counts it on the company that delivered.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Company = cls.env["res.company"]
        cls.parent = Company.create({"name": "Parent Co Sale", "vat": "VAT-PARENT"})
        cls.store = Company.create({"name": "Store Co Sale", "parent_id": cls.parent.id})
        cls.branch = Company.create({"name": "Branch B Sale", "parent_id": cls.parent.id})
        cls.companies = cls.parent + cls.store + cls.branch
        cls.env.user.company_ids = [Command.link(company.id) for company in cls.companies]
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=cls.companies.ids))
        # In tests Odoo creates a warehouse for every new company.
        cls.env["stock.warehouse"].search([("company_id", "=", cls.branch.id)]).active = False
        cls.warehouse = cls.env["stock.warehouse"].search([("company_id", "=", cls.parent.id)], limit=1)
        cls.store_warehouse = cls.env["stock.warehouse"].search([("company_id", "=", cls.store.id)], limit=1)
        (cls.warehouse + cls.store_warehouse).delivery_steps = "ship_only"
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")

        cls.receivable = cls._create_account("ARSALE", "Receivable", "asset_receivable")
        cls.income = cls._create_account("INSALE", "Income", "income")
        cls.expense = cls._create_account("EXSALE", "Expense", "expense")
        cls.valuation = cls._create_account("SVSALE", "Stock Valuation", "asset_current")
        cls.price_difference = cls._create_account("PDSALE", "Price Difference", "expense")
        cls.env["account.journal"].create(
            {
                "name": "Sales",
                "code": "SASAL",
                "type": "sale",
                "company_id": cls.parent.id,
                "default_account_id": cls.income.id,
            }
        )
        cls.journal_stock = cls.env["account.journal"].create(
            {"name": "Stock", "code": "STSAL", "type": "general", "company_id": cls.parent.id}
        )
        cls.partner = cls.env["res.partner"].create({"name": "Customer Sale"})
        for company in cls.companies:
            cls.partner.with_company(company).property_account_receivable_id = cls.receivable

    @classmethod
    def _create_account(cls, code, name, account_type):
        return cls.env["account.account"].create(
            {"code": code, "name": name, "account_type": account_type, "company_ids": [Command.link(cls.parent.id)]}
        )

    def _create_product(self, cost_method, shared="none", by_lot=False):
        categ = self.env["product.category"].create({"name": "Category %s" % cost_method})
        for company in self.companies:
            categ.with_company(company).write(
                {
                    "property_cost_method": cost_method,
                    "property_valuation": "real_time",
                    "property_account_income_categ_id": self.income.id,
                    "property_account_expense_categ_id": self.expense.id,
                    "property_stock_valuation_account_id": self.valuation.id,
                    "property_stock_journal": self.journal_stock.id,
                    "property_price_difference_account_id": self.price_difference.id,
                }
            )
        categ.shared_to_branches = shared
        return self.env["product.product"].create(
            {
                "name": "Product %s" % cost_method,
                "is_storable": True,
                "categ_id": categ.id,
                "invoice_policy": "order",
                "tracking": "lot" if by_lot else False,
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

    def _receive(self, product, cost, quantity=10.0, warehouse=None):
        warehouse = warehouse or self.warehouse
        lot = self.env["stock.lot"]
        if product.tracking == "lot":
            lot = lot.create({"name": "L%d" % cost, "product_id": product.id})
        move = (
            self.env["stock.move"]
            .with_company(warehouse.company_id)
            .create(
                {
                    "product_id": product.id,
                    "product_uom_qty": quantity,
                    "location_id": self.supplier_location.id,
                    "location_dest_id": warehouse.lot_stock_id.id,
                    "company_id": warehouse.company_id.id,
                    "price_unit": cost,
                    "value_manual": cost * quantity,
                }
            )
        )
        move._action_confirm()
        self._set_done(move, quantity, lot)
        return lot

    def _sell(self, product, quantity, warehouse=None, delivered=None, lot=None):
        """Sale order of the branch, delivered from another company's warehouse."""
        order = (
            self.env["sale.order"]
            .with_company(self.branch)
            .create(
                {
                    "partner_id": self.partner.id,
                    "company_id": self.branch.id,
                    "warehouse_id": (warehouse or self.warehouse).id,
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
        )
        order.action_confirm()
        move = order.order_line.move_ids
        if delivered != 0:
            self._set_done(move, delivered or quantity, lot)
        return order, move

    def _invoice(self, order, quantity=None, user=None):
        invoice = order._create_invoices()
        invoice.invoice_date = "2026-01-15"
        if quantity:
            invoice.invoice_line_ids.quantity = quantity
        self.assertEqual(invoice.company_id, self.branch)
        if user:
            self.env.invalidate_all()
            env = self.env(user=user, context={"allowed_company_ids": user.company_ids.ids})
            invoice.with_env(env).action_post()
        else:
            invoice.action_post()
        return invoice

    def _assert_cogs(self, invoice, amount):
        """The whole entry: ``amount`` out of stock and into expense, and nothing else."""
        balances = {}
        for line in invoice.line_ids.filtered(lambda line: line.display_type == "cogs"):
            balances[line.account_id.name] = balances.get(line.account_id.name, 0.0) + line.balance
        self.assertEqual(balances, {"Stock Valuation": -amount, "Expense": amount})

    def _accounting_values(self, **kwargs):
        return tuple(
            company.get_inventory_accounting_value(**kwargs).get(self.valuation, 0.0) for company in self.companies
        )

    # -------------------------------------------------------------------------
    # Cost of goods sold: the value of the delivery, with no code of the module
    # -------------------------------------------------------------------------

    def test_cogs_is_the_value_of_the_delivery(self):
        for cost_method, expected in (("standard", 400.0), ("average", 600.0), ("fifo", 400.0)):
            with self.subTest(cost_method):
                product = self._create_product(cost_method)
                if cost_method == "standard":
                    product.standard_price = 100.0
                self._receive(product, 100.0)
                self._receive(product, 200.0)

                order, delivery = self._sell(product, 4.0)

                self.assertEqual(delivery.company_id, self.parent)
                self.assertEqual(delivery.value, -expected)
                self._assert_cogs(self._invoice(order), expected)

    def test_cogs_fifo_by_lot(self):
        """The cost is the one of the lot sold, not the first one received."""
        product = self._create_product("fifo", by_lot=True)
        self._receive(product, 100.0)
        lot_200 = self._receive(product, 200.0)

        order, _delivery = self._sell(product, 2.0, lot=lot_200)

        self._assert_cogs(self._invoice(order), 400.0)

    def test_cogs_of_partial_invoices_and_credit_note(self):
        product = self._create_product("average")
        self._receive(product, 100.0)
        order, _delivery = self._sell(product, 10.0)

        self._assert_cogs(self._invoice(order, 4.0), 400.0)
        second = self._invoice(order)
        self._assert_cogs(second, 600.0)

        # The cost changes before the credit note: it gives back what was booked.
        self._receive(product, 300.0)
        refund = second._reverse_moves([{"invoice_date": "2026-01-16", "date": "2026-01-16"}])
        refund.invoice_line_ids.quantity = 2.0
        refund.action_post()
        self._assert_cogs(refund, -200.0)
        self.assertEqual(self._accounting_values(), (-800.0, 0.0, 0.0))

    def test_unified_cost_on_a_branch_without_warehouse(self):
        """Parent buys at 100 and a store at 200: the branch without stock sells at 150."""
        product = self._create_product("average", shared="group_cost")
        self._receive(product, 100.0)
        self._receive(product, 200.0, warehouse=self.store_warehouse)
        self.assertEqual([product.with_company(c).standard_price for c in self.companies], [150.0] * 3)

        order, _delivery = self._sell(product, 4.0)

        self._assert_cogs(self._invoice(order), 600.0)

    def test_unified_fifo_takes_from_the_stack_of_the_group(self):
        """Parent buys at 100 and a store at 200: the oldest units go first, whoever delivers."""
        product = self._create_product("fifo", shared="group_cost")
        self._receive(product, 100.0)
        self._receive(product, 200.0, warehouse=self.store_warehouse)

        from_parent, _delivery = self._sell(product, 4.0)
        self._assert_cogs(self._invoice(from_parent), 400.0)
        with self.subTest("6 at 100 and 2 at 200"):
            from_store, _delivery = self._sell(product, 8.0, warehouse=self.store_warehouse)
            self._assert_cogs(self._invoice(from_store), 1000.0)
        with self.subTest("invoiced before the delivery"):
            order, delivery = self._sell(product, 3.0, delivered=0)
            invoice = self._invoice(order)
            self._set_done(delivery, 3.0)
            self._assert_cogs(invoice, 600.0)
        # What is left on each company, at 200.
        values = [
            product.with_company(company).with_context(allowed_company_ids=company.ids).total_value
            for company in self.companies
        ]
        self.assertEqual(values, [600.0, 400.0, 0.0])

    def test_unified_cost_invoiced_before_the_delivery(self):
        """With nothing delivered the branch takes the group's cost."""
        product = self._create_product("average", shared="group_cost")
        self._receive(product, 100.0)

        order, _move = self._sell(product, 4.0, delivered=0)

        self._assert_cogs(self._invoice(order), 400.0)

    def _branch_user(self, company, login):
        return new_test_user(
            self.env,
            login=login,
            groups="base.group_user,account.group_account_invoice,stock.group_stock_user",
            company_id=company.id,
            company_ids=[Command.set(company.ids)],
        )

    def test_branch_user_does_not_read_other_companies(self):
        """The cost is given for the user's own invoices only, and no value of the parent."""
        product = self._create_product("average")
        self._receive(product, 100.0)
        invoice = self._invoice(self._sell(product, 4.0)[0])
        line = invoice.invoice_line_ids
        self.env.invalidate_all()

        other_user = self._branch_user(self.store, "store_only_sale")
        for method in ("_get_cogs_value", "_use_inventory_valuation"):
            with self.subTest(method), self.assertRaises(AccessError):
                getattr(line.with_user(other_user).with_context(allowed_company_ids=self.store.ids), method)()

        self.assertEqual(self.parent.get_inventory_accounting_value().get(self.valuation), -400.0)
        user = self._branch_user(self.branch, "branch_only_value")
        parent = self.parent.with_user(user).with_context(allowed_company_ids=self.branch.ids)
        # The core may raise an access error before: only what this module adds is checked.
        with patch.object(AccountCompany, "get_inventory_accounting_value", lambda company, at_date=None: {}):
            self.assertFalse(parent.get_inventory_accounting_value())

    def test_branch_user_invoices_a_sale_of_the_parent(self):
        """The sales order is also on the company the user cannot access."""
        product = self._create_product("average")
        self._receive(product, 100.0)
        order = (
            self.env["sale.order"]
            .with_company(self.parent)
            .create(
                {
                    "partner_id": self.partner.id,
                    "company_id": self.parent.id,
                    "warehouse_id": self.warehouse.id,
                    "order_line": [Command.create({"product_id": product.id, "product_uom_qty": 4.0})],
                }
            )
        )
        order.action_confirm()
        self._set_done(order.order_line.move_ids, 4.0)
        invoice = (
            self.env["account.move"]
            .with_company(self.branch)
            .create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.branch.id,
                    "partner_id": self.partner.id,
                    "invoice_date": "2026-01-15",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "product_id": product.id,
                                "quantity": 4.0,
                                "price_unit": 150.0,
                                "tax_ids": [Command.clear()],
                                "sale_line_ids": [Command.link(order.order_line.id)],
                            }
                        )
                    ],
                }
            )
        )
        user = self._branch_user(self.branch, "branch_only_parent_order")
        self.env.invalidate_all()
        invoice.with_user(user).with_context(allowed_company_ids=self.branch.ids).action_post()
        self._assert_cogs(invoice, 400.0)

    def test_deliveries_already_read_by_the_user(self):
        """Other modules read the deliveries before posting: the user sees none, and that result
        must not be the one the cost is taken from."""
        for fname in ("cogs_move_ids", "sale_line_ids.move_ids"):
            with self.subTest(fname):
                product = self._create_product("average")
                self._receive(product, 100.0)
                invoice = self._sell(product, 4.0)[0]._create_invoices()
                invoice.invoice_date = "2026-01-15"
                user = self._branch_user(self.branch, "branch_cache_%s" % fname[:4])
                self.env.invalidate_all()
                invoice = invoice.with_user(user).with_context(allowed_company_ids=self.branch.ids)
                self.assertFalse(invoice.invoice_line_ids.mapped(fname))
                invoice.action_post()
                self._assert_cogs(invoice, 400.0)

    def test_user_without_access_to_the_parent_posts(self):
        product = self._create_product("average")
        self._receive(product, 100.0)
        order, _delivery = self._sell(product, 4.0)
        user = self._branch_user(self.branch, "branch_only_sale")

        self._assert_cogs(self._invoice(order, user=user), 400.0)
        branch = self.branch.with_env(self.env(user=user, context={"allowed_company_ids": self.branch.ids}))
        self.assertFalse(branch.get_inventory_accounting_value().get(self.valuation))

    # -------------------------------------------------------------------------
    # Accounting value of the inventory: on the company that delivered
    # -------------------------------------------------------------------------

    def test_each_sale_counts_on_the_company_that_delivered(self):
        """The same branch sells from the parent and from a store."""
        product = self._create_product("average")
        self._receive(product, 100.0)
        self._receive(product, 200.0, warehouse=self.store_warehouse)

        self._invoice(self._sell(product, 4.0)[0])
        self.assertEqual(self._accounting_values(), (-400.0, 0.0, 0.0))
        self._invoice(self._sell(product, 1.0, warehouse=self.store_warehouse)[0])
        self.assertEqual(self._accounting_values(), (-400.0, -200.0, 0.0))

        self.assertEqual(self._accounting_values(at_date="2026-01-14"), (0.0, 0.0, 0.0))
        self.assertEqual(self._accounting_values(at_date="2026-01-15"), (-400.0, -200.0, 0.0))

    def test_unmarked_companies_keep_their_entries(self):
        product = self._create_product("average")
        self._receive(product, 100.0)
        self._receive(product, 200.0, warehouse=self.store_warehouse)
        self._invoice(self._sell(product, 4.0)[0])
        self._invoice(self._sell(product, 1.0, warehouse=self.store_warehouse)[0])

        # The store has its own tax ID: what it delivered stays on the branch.
        self.store.cogs_on_delivering_company = False
        self.assertEqual(self._accounting_values(), (-400.0, 0.0, -200.0))

        self.branch.cogs_on_delivering_company = False
        self.assertEqual(self._accounting_values(), (0.0, 0.0, -600.0))

    def test_line_delivered_from_two_companies(self):
        """The cost is split by the value each company delivered."""
        product = self._create_product("average")
        self._receive(product, 100.0)
        self._receive(product, 200.0, warehouse=self.store_warehouse)
        order, _move = self._sell(product, 3.0, delivered=2.0)
        pending = order.order_line.move_ids.filtered(lambda m: m.state != "done")
        pending._action_cancel()
        extra = (
            self.env["stock.move"]
            .with_company(self.store)
            .create(
                {
                    "product_id": product.id,
                    "product_uom_qty": 1.0,
                    "location_id": self.store_warehouse.lot_stock_id.id,
                    "location_dest_id": self.env.ref("stock.stock_location_customers").id,
                    "company_id": self.store.id,
                    "sale_line_id": order.order_line.id,
                }
            )
        )
        extra._action_confirm()
        self._set_done(extra, 1.0)

        self._assert_cogs(self._invoice(order), 400.0)

        self.assertEqual(self._accounting_values(), (-200.0, -200.0, 0.0))

    def _buy(self, product, cost, quantity=10.0):
        """Purchase order received on the parent and billed on the branch."""
        order = (
            self.env["purchase.order"]
            .with_company(self.parent)
            .create(
                {
                    "partner_id": self.partner.id,
                    "company_id": self.parent.id,
                    "picking_type_id": self.warehouse.in_type_id.id,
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
        self._set_done(order.order_line.move_ids, quantity)
        return order

    def _bill(self, order, cost, quantity=10.0, move_type="in_invoice"):
        line = order.order_line
        bill = (
            self.env["account.move"]
            .with_company(self.branch)
            .create(
                {
                    "move_type": move_type,
                    "company_id": self.branch.id,
                    "journal_id": self.purchase_journal.id,
                    "partner_id": self.partner.id,
                    "invoice_date": "2026-01-15",
                    "date": "2026-01-15",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "product_id": line.product_id.id,
                                "purchase_line_id": line.id,
                                "quantity": quantity,
                                "price_unit": cost,
                                "tax_ids": [Command.clear()],
                            }
                        )
                    ],
                }
            )
        )
        bill.action_post()
        return bill

    def test_bill_counts_on_the_company_that_received(self):
        if "purchase_line_id" not in self.env["stock.move"]._fields:
            self.skipTest("purchase_stock is not installed")
        self.purchase_journal = self.env["account.journal"].create(
            {"name": "Purchases", "code": "PUSAL", "type": "purchase", "company_id": self.parent.id}
        )
        payable = self._create_account("APSALE", "Payable", "liability_payable")
        for company in self.companies:
            self.partner.with_company(company).property_account_payable_id = payable
        product = self._create_product("fifo")
        order = self._buy(product, 100.0)
        bill = self._bill(order, 100.0)
        self.assertEqual(bill.invoice_line_ids.account_id, self.valuation)
        self.assertEqual(self._accounting_values(), (1000.0, 0.0, 0.0))

        self._invoice(self._sell(product, 4.0)[0])
        self.assertEqual(self._accounting_values(), (600.0, 0.0, 0.0))
        self.assertEqual(self.parent.get_inventory_value().get(self.valuation), 600.0)

        self._bill(order, 100.0, quantity=2.0, move_type="in_refund")
        self.assertEqual(self._accounting_values(), (400.0, 0.0, 0.0))
        self.assertEqual(self._accounting_values(at_date="2026-01-14"), (0.0, 0.0, 0.0))

        self.branch.cogs_on_delivering_company = False
        self.assertEqual(self._accounting_values(), (0.0, 0.0, 400.0))

    def test_warning_when_the_branch_has_invoices(self):
        def onchange(company):
            values = {"cogs_on_delivering_company": not company.cogs_on_delivering_company}
            return company.onchange(values, list(values), {"cogs_on_delivering_company": {}}).get("warning")

        self.assertFalse(onchange(self.branch))
        product = self._create_product("average")
        self._receive(product, 100.0)
        self._invoice(self._sell(product, 1.0)[0])
        self.assertIn("next closing", onchange(self.branch)["message"])
        self.assertFalse(onchange(self.store))
