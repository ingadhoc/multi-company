from odoo import Command
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestBranchSharedCogs(TransactionCase):
    """COGS de una branch para categorías con valoración compartida.

    Los datos se crean a mano (sin plan de cuentas ni demo data) para que el test
    corra igual en una base mínima y en una base OBA completa.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.parent_company = cls.env["res.company"].create({"name": "Parent Co 71584"})
        cls.branch_company = cls.env["res.company"].create(
            {"name": "Branch Co 71584", "parent_id": cls.parent_company.id}
        )
        cls.env.user.company_ids = [Command.link(cls.parent_company.id), Command.link(cls.branch_company.id)]
        # La branch va primera: la propagación de shared_to_branches solo alcanza
        # a las branches accesibles en el contexto.
        cls.env = cls.env(
            context=dict(cls.env.context, allowed_company_ids=[cls.branch_company.id, cls.parent_company.id])
        )

        # The shared valuation is for stock on the parent: in tests Odoo creates a
        # warehouse for every new company, so the branch's one is archived.
        cls.env["stock.warehouse"].search([("company_id", "=", cls.branch_company.id)]).active = False

        cls.account_receivable = cls._create_account(cls, "AR71584", "Receivable", "asset_receivable")
        cls.account_income = cls._create_account(cls, "IN71584", "Income", "income")
        cls.account_expense = cls._create_account(cls, "EX71584", "Expense", "expense")
        cls.account_stock_valuation = cls._create_account(cls, "SV71584", "Stock Valuation", "asset_current")

        cls.journal_sale = (
            cls.env["account.journal"]
            .with_company(cls.parent_company)
            .create(
                {
                    "name": "Sales 71584",
                    "code": "SA716",
                    "type": "sale",
                    "company_id": cls.parent_company.id,
                    "default_account_id": cls.account_income.id,
                }
            )
        )
        cls.journal_stock = (
            cls.env["account.journal"]
            .with_company(cls.parent_company)
            .create(
                {
                    "name": "Stock 71584",
                    "code": "ST716",
                    "type": "general",
                    "company_id": cls.parent_company.id,
                }
            )
        )

        cls.categ = (
            cls.env["product.category"]
            .with_company(cls.parent_company)
            .create(
                {
                    "name": "Shared FIFO 71584",
                    "property_cost_method": "fifo",
                    "property_valuation": "real_time",
                    "shared_to_branches": "parent_stock",
                    "property_account_income_categ_id": cls.account_income.id,
                    "property_account_expense_categ_id": cls.account_expense.id,
                    "property_stock_valuation_account_id": cls.account_stock_valuation.id,
                    "property_stock_journal": cls.journal_stock.id,
                }
            )
        )

        cls.product = (
            cls.env["product.product"]
            .with_company(cls.parent_company)
            .create(
                {
                    "name": "Product 71584",
                    "is_storable": True,
                    "categ_id": cls.categ.id,
                    "standard_price": 100.0,
                }
            )
        )

        # Entrada valorizada en el padre: 10 unidades a 100 => el stack FIFO del
        # padre vale 100 por unidad.
        warehouse = cls.env["stock.warehouse"].search([("company_id", "=", cls.parent_company.id)], limit=1)
        move = (
            cls.env["stock.move"]
            .with_company(cls.parent_company)
            .create(
                {
                    "product_id": cls.product.id,
                    "product_uom_qty": 10.0,
                    "location_id": cls.env.ref("stock.stock_location_suppliers").id,
                    "location_dest_id": warehouse.lot_stock_id.id,
                    "company_id": cls.parent_company.id,
                }
            )
        )
        move._action_confirm()
        move.quantity = 10.0
        move.picked = True
        move._action_done()
        cls.parent_in_move = move

        # Precio estándar distinto del costo real de la entrada: si el COGS sale 500
        # es porque cayó al standard price en vez de valuar contra el FIFO del padre.
        cls.product.with_company(cls.parent_company).standard_price = 500.0

        cls.partner = cls.env["res.partner"].create({"name": "Customer 71584"})
        for company in (cls.parent_company, cls.branch_company):
            cls.partner.with_company(company).property_account_receivable_id = cls.account_receivable

    def _create_account(self, code, name, account_type):
        return (
            self.env["account.account"]
            .with_company(self.parent_company)
            .create(
                {
                    "code": code,
                    "name": name,
                    "account_type": account_type,
                    "company_ids": [Command.link(self.parent_company.id)],
                }
            )
        )

    def _create_branch_invoice(self, quantity=3.0):
        """Factura de la branch sin movimientos de stock asociados."""
        return (
            self.env["account.move"]
            .with_company(self.branch_company)
            .create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.branch_company.id,
                    "partner_id": self.partner.id,
                    "journal_id": self.journal_sale.id,
                    "invoice_date": "2026-01-15",
                    "invoice_date_due": "2026-01-15",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "quantity": quantity,
                                "price_unit": 150.0,
                                "tax_ids": [Command.clear()],
                            }
                        )
                    ],
                }
            )
        )

    def test_setup_is_the_fifo_without_moves_scenario(self):
        """El escenario es el que dispara la rama FIFO sin movimientos de stock."""
        invoice = self._create_branch_invoice()
        line = invoice.invoice_line_ids

        self.assertEqual(invoice.company_id, self.branch_company)
        self.assertTrue(invoice.company_id.parent_id)
        self.assertEqual(self.categ.with_company(self.parent_company).shared_to_branches, "parent_stock")
        self.assertEqual(self.product.with_company(self.parent_company).cost_method, "fifo")
        self.assertEqual(self.product.with_company(self.branch_company).valuation, "real_time")
        self.assertFalse(line._get_stock_moves().filtered(lambda m: m.state == "done"))

    def test_cogs_value_uses_parent_fifo_stack(self):
        """Sin stock moves y con FIFO, el COGS se valúa contra el FIFO del padre.

        Antes del fix este camino leía `stock.valuation.layer`, modelo eliminado en
        Odoo 19, y levantaba KeyError.
        """
        invoice = self._create_branch_invoice()

        self.assertEqual(invoice.invoice_line_ids._get_cogs_value(), 100.0)

    def test_post_generates_balanced_cogs_at_parent_cost(self):
        """Confirmar la factura genera el par de COGS al costo del padre."""
        invoice = self._create_branch_invoice()

        invoice.action_post()

        cogs_lines = invoice.line_ids.filtered(lambda line: line.display_type == "cogs")
        self.assertEqual(len(cogs_lines), 2)
        self.assertEqual(sum(cogs_lines.mapped("debit")), 300.0)
        self.assertEqual(sum(cogs_lines.mapped("credit")), 300.0)
        self.assertEqual(
            cogs_lines.filtered(lambda line: line.debit).account_id,
            self.account_expense,
        )
        self.assertEqual(
            cogs_lines.filtered(lambda line: line.credit).account_id,
            self.account_stock_valuation,
        )

    def test_branch_without_stock_leaves_out_the_parent_cogs(self):
        """The report asks for the value with no accounts: the branch has no stock, so
        no product is valued there and the accounts come from the categories."""
        invoice = self._create_branch_invoice()
        invoice.action_post()
        report = self.env["stock_account.stock.valuation.report"]

        self.assertFalse(self.branch_company.stock_accounting_value().get(self.account_stock_valuation))
        self.assertEqual(self.parent_company.stock_accounting_value()[self.account_stock_valuation], -300.0)
        branch_data = report.with_company(self.branch_company)._get_report_data()
        self.assertFalse(branch_data["initial_balance"]["value"])

    def test_cogs_value_falls_back_to_standard_price_without_parent_stock(self):
        """Sin entradas en el padre, FIFO extrapola con el precio estándar del padre."""
        product = (
            self.env["product.product"]
            .with_company(self.parent_company)
            .create(
                {
                    "name": "Product 71584 sin stock",
                    "is_storable": True,
                    "categ_id": self.categ.id,
                    "standard_price": 250.0,
                }
            )
        )
        invoice = self._create_branch_invoice()
        invoice.invoice_line_ids.product_id = product

        self.assertEqual(invoice.invoice_line_ids._get_cogs_value(), 250.0)

    def test_cogs_value_untouched_when_category_not_shared(self):
        """Categoría sin shared_to_branches: el override no interviene."""
        categ = (
            self.env["product.category"]
            .with_company(self.parent_company)
            .create(
                {
                    "name": "Not shared 71584",
                    "property_cost_method": "standard",
                    "property_valuation": "real_time",
                    "property_account_income_categ_id": self.account_income.id,
                    "property_account_expense_categ_id": self.account_expense.id,
                    "property_stock_valuation_account_id": self.account_stock_valuation.id,
                    "property_stock_journal": self.journal_stock.id,
                }
            )
        )
        product = (
            self.env["product.product"]
            .with_company(self.parent_company)
            .create(
                {
                    "name": "Product 71584 no compartido",
                    "is_storable": True,
                    "categ_id": categ.id,
                    "standard_price": 900.0,
                }
            )
        )
        # Cada compañía con su propio costo: sin categoría compartida el COGS de la
        # branch se valúa con el costo de la branch, no con el del padre.
        product.with_company(self.branch_company).standard_price = 70.0
        invoice = self._create_branch_invoice()
        invoice.invoice_line_ids.product_id = product

        self.assertEqual(categ.with_company(self.parent_company).shared_to_branches, "none")
        self.assertEqual(invoice.invoice_line_ids._get_cogs_value(), 70.0)

    def _branch_only_env(self):
        """Environment of a user that can only access the branch, not the parent."""
        user = new_test_user(
            self.env,
            login="branch_only_71584",
            groups="base.group_user,account.group_account_invoice,stock.group_stock_user",
            company_id=self.branch_company.id,
            company_ids=[Command.set(self.branch_company.ids)],
        )
        # Drop values computed as admin so they are recomputed as the branch user.
        self.env.invalidate_all()
        return self.env(user=user, context=dict(self.env.context, allowed_company_ids=self.branch_company.ids))

    def test_branch_only_user_posts_invoice(self):
        """A user without access to the parent can post a branch invoice."""
        invoice = self._create_branch_invoice()

        invoice.with_env(self._branch_only_env()).action_post()

        self.assertEqual(invoice.state, "posted")
        cogs_lines = invoice.line_ids.filtered(lambda line: line.display_type == "cogs")
        self.assertEqual(sum(cogs_lines.mapped("debit")), 300.0)

    def test_branch_only_user_reads_shared_product_cost(self):
        """A user without access to the parent can open a shared product."""
        env = self._branch_only_env()

        for product in (self.product.with_env(env), self.product.product_tmpl_id.with_env(env)):
            self.assertTrue(product.is_cost_shared_from_parent)
            self.assertEqual(product.parent_standard_price, 500.0)

<<<<<<< 075276f7fbc054d4194461248727d06f6d5689b8
    def _create_done_receipt(self, company, origin):
        """Done receipt of 10 units in a picking with the given origin.

        The branch's warehouse is archived (shared valuation is for stock on the
        parent): its locations still receive the move this test needs.
        """
        warehouse = (
            self.env["stock.warehouse"]
            .with_context(active_test=False)
            .search([("company_id", "=", company.id)], limit=1)
        )
        picking = (
            self.env["stock.picking"]
            .with_company(company)
            .create(
                {
                    "picking_type_id": warehouse.in_type_id.id,
                    "location_id": self.env.ref("stock.stock_location_suppliers").id,
                    "location_dest_id": warehouse.lot_stock_id.id,
                    "origin": origin,
                    "company_id": company.id,
                    "move_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "product_uom_qty": 10.0,
                                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                                "location_dest_id": warehouse.lot_stock_id.id,
                                "company_id": company.id,
                            }
                        )
                    ],
                }
            )
        )
        picking.action_confirm()
        picking.move_ids.quantity = 10.0
        picking.move_ids.picked = True
        picking.move_ids._action_done()
        return picking.move_ids

    def test_branch_only_user_gets_parent_fifo_cost_from_moves(self):
        """With done moves, a branch-only user values the COGS with the parent FIFO moves."""
        # Receipts are valued at the standard price of the moment.
        self.product.with_company(self.parent_company).standard_price = 100.0
        self._create_done_receipt(self.parent_company, "PO71584")
        branch_move = self._create_done_receipt(self.branch_company, "PO71584")
        self.product.with_company(self.parent_company).standard_price = 500.0

        price_unit = (
            branch_move.with_env(self._branch_only_env())
            .with_context(branch_company=self.branch_company.id)
            ._get_cogs_price_unit(3.0)
        )

        self.assertEqual(price_unit, 100.0)

||||||| 9593cd55333a4b5186ad55dde14c3dba75951191
    def _create_done_receipt(self, company, origin, quantity=10.0):
        """Done receipt of `quantity` units (10 by default) in a picking with the given origin.

        The branch's warehouse is archived (shared valuation is for stock on the
        parent): its locations still receive the move this test needs.
        """
        warehouse = (
            self.env["stock.warehouse"]
            .with_context(active_test=False)
            .search([("company_id", "=", company.id)], limit=1)
        )
        picking = (
            self.env["stock.picking"]
            .with_company(company)
            .create(
                {
                    "picking_type_id": warehouse.in_type_id.id,
                    "location_id": self.env.ref("stock.stock_location_suppliers").id,
                    "location_dest_id": warehouse.lot_stock_id.id,
                    "origin": origin,
                    "company_id": company.id,
                    "move_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "product_uom_qty": quantity,
                                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                                "location_dest_id": warehouse.lot_stock_id.id,
                                "company_id": company.id,
                            }
                        )
                    ],
                }
            )
        )
        picking.action_confirm()
        picking.move_ids.quantity = quantity
        picking.move_ids.picked = True
        picking.move_ids._action_done()
        return picking.move_ids

    def test_branch_only_user_gets_parent_fifo_cost_from_moves(self):
        """With done moves, a branch-only user values the COGS with the parent FIFO moves."""
        # Receipts are valued at the standard price of the moment.
        self.product.with_company(self.parent_company).standard_price = 100.0
        self._create_done_receipt(self.parent_company, "PO71584")
        branch_move = self._create_done_receipt(self.branch_company, "PO71584")
        self.product.with_company(self.parent_company).standard_price = 500.0

        price_unit = (
            branch_move.with_env(self._branch_only_env())
            .with_context(branch_company=self.branch_company.id)
            ._get_cogs_price_unit(3.0)
        )

        self.assertEqual(price_unit, 100.0)

    def test_inventory_cost_difference_uses_given_quantity(self):
        """The difference is valued on the invoiced quantity, not on every move of the line."""
        self.product.with_company(self.parent_company).standard_price = 100.0
        self._create_done_receipt(self.parent_company, "PO71584D")
        # A cost the branch kept from before the category was shared: a branch user cannot set it.
        self.product.with_company(self.branch_company).with_context(disable_auto_revaluation=True).standard_price = 60.0
        branch_move = self._create_done_receipt(self.branch_company, "PO71584D")

        difference = branch_move._get_inventory_cost_difference(self.branch_company, self.parent_company, 4.0)

        self.assertEqual(difference, (100.0 - 60.0) * 4.0)

    def _setup_difference_scenario(self, delivered_qty):
        """Parent cost 100, a branch cost of 60, and `delivered_qty` units delivered by the branch."""
        self.price_difference_account = self._create_account("PD71584", "Price Difference", "expense")
        self.categ.with_company(
            self.parent_company
        ).property_price_difference_account_id = self.price_difference_account
        self.product.with_company(self.parent_company).standard_price = 100.0
        self._create_done_receipt(self.parent_company, "PO71584E")
        self.product.with_company(self.branch_company).with_context(disable_auto_revaluation=True).standard_price = 60.0
        return self._create_done_receipt(self.branch_company, "PO71584E", delivered_qty)

    def _post_over_moves(self, invoice, moves):
        """Post the invoice as if its lines came from the given stock moves; return the booked difference."""
        with patch.object(type(self.env["account.move.line"]), "_get_stock_moves", lambda lines: moves):
            invoice.action_post()
        difference_lines = invoice.line_ids.filtered(
            lambda line: line.display_type == "cogs" and line.account_id == self.price_difference_account
        )
        return sum(difference_lines.mapped("balance"))

    def test_partial_invoices_book_the_difference_on_their_own_quantity(self):
        """Deliver 10 and invoice 4 and then 6: each invoice books the difference of its own units."""
        moves = self._setup_difference_scenario(delivered_qty=10.0)

        first = self._create_branch_invoice(quantity=4.0)
        second = self._create_branch_invoice(quantity=6.0)

        self.assertEqual(self._post_over_moves(first, moves), (100.0 - 60.0) * 4.0)
        self.assertEqual(self._post_over_moves(second, moves), (100.0 - 60.0) * 6.0)

    def test_invoice_of_more_than_delivered_books_the_difference_on_the_invoiced_quantity(self):
        """Invoicing 10 with 4 delivered books the difference of the 10: it is only booked when invoicing."""
        moves = self._setup_difference_scenario(delivered_qty=4.0)

        invoice = self._create_branch_invoice(quantity=10.0)

        self.assertEqual(self._post_over_moves(invoice, moves), (100.0 - 60.0) * 10.0)

    def test_invoice_before_any_delivery_books_no_difference(self):
        """Without done moves there is no pair: the difference of those units is not booked later either."""
        self._setup_difference_scenario(delivered_qty=10.0)

        invoice = self._create_branch_invoice(quantity=4.0)

        self.assertEqual(self._post_over_moves(invoice, self.env["stock.move"]), 0.0)

=======
>>>>>>> 01744a66e36ac5be7ac3c8abeec7f82cfc00060a
    def test_branch_only_user_gets_stock_accounting_value(self):
        """A user without access to the parent can compute the branch stock valuation."""
        branch = self.branch_company.with_env(self._branch_only_env())

        self.assertIsInstance(branch.stock_accounting_value(), dict)
