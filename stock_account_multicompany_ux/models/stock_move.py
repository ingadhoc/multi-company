from odoo import models
from odoo.fields import Domain


class StockMove(models.Model):
    _inherit = "stock.move"

    def _search(self, domain, offset=0, limit=None, order=None, **kwargs):
        """While the root computes a group_cost average, its moves are the group's.

        The core's average searches ('company_id', '=', root): it becomes the group,
        without the transfers inside it. Other searches are left as they are.
        """
        group_ids = self.env.context.get("group_cost_company_ids")
        if group_ids:
            root_id = self.env.company.id
            widened = False

            def widen(condition):
                nonlocal widened
                value = condition.value
                if condition.field_expr == "company_id" and (
                    (condition.operator == "=" and value == root_id)
                    or (condition.operator == "in" and list(value) == [root_id])
                ):
                    widened = True
                    return Domain("company_id", "in", group_ids)
                return condition

            self = self.with_context(group_cost_company_ids=None)  # noqa: PLW0642
            new_domain = Domain(domain).map_conditions(widen)
            if widened:
                domain = new_domain & ~self._get_intra_group_domain(group_ids)
        return super()._search(domain, offset=offset, limit=limit, order=order, **kwargs)

    def _set_value(self, recompute_date=None, skip_check=False):
        """A group_cost receipt whose units another company of the group already sold.

        The core only looks for later deliveries of the receipt's own company: when they
        are on another company of the group, the root replays the group's average.
        """
        res = super()._set_value(recompute_date=recompute_date, skip_check=skip_check)
        if skip_check:
            return res
        for root, moves in self._get_group_cost_in_moves().items():
            group = root._get_cost_group()
            from_date = min([recompute_date, *moves.mapped("date")] if recompute_date else moves.mapped("date"))
            later_outs = self.sudo().search_fetch(
                Domain("product_id", "in", moves.product_id.ids)
                & Domain("company_id", "in", group.ids)
                & Domain("is_out", "=", True)
                & Domain("state", "=", "done")
                & Domain("date", ">=", from_date)
                & ~self._get_intra_group_domain(group.ids),
                ["company_id"],
            )
            # Deliveries of the receipt's own company: the core already replays them.
            if later_outs and not (later_outs.company_id & moves.company_id):
                products = moves.product_id.sudo().with_company(root)
                res |= products._correct_inventory_valuation(from_date)
        return res

    def _get_group_cost_in_moves(self):
        """Done receipts of group_cost products valued by average, by root company."""
        by_root = {}
        for move in self.filtered(lambda m: m.is_in and m.state == "done" and not m.product_id.lot_valuated):
            root = move.company_id.root_id
            if root == move.company_id and not root.child_ids:
                continue
            product = move.product_id.with_company(root)
            if product.categ_id._get_shared_valuation(root) != "group_cost" or product.cost_method != "average":
                continue
            by_root.setdefault(root, self.browse())
            by_root[root] |= move
        return by_root

    def _get_intra_group_domain(self, group_ids):
        """Moves between companies of the group: transfers, sales and purchases between them.

        A move belongs to one company and is chained to, or done with the partner of,
        another company of the group; or it returns one of those.
        """
        companies = self.env["res.company"].sudo().browse(group_ids)
        parts = []
        for company in companies:
            others = companies - company
            if not others:
                continue
            partner_ids = others.partner_id.ids
            parts.append(
                Domain("company_id", "=", company.id)
                & Domain.OR(
                    [
                        Domain("move_orig_ids", "any", [("company_id", "in", others.ids)]),
                        Domain("move_dest_ids", "any", [("company_id", "in", others.ids)]),
                        Domain("partner_id.commercial_partner_id", "in", partner_ids),
                        Domain("picking_id.partner_id.commercial_partner_id", "in", partner_ids),
                    ]
                )
            )
        intra = Domain.OR(parts)
        return intra | Domain("origin_returned_move_id", "any", intra)

    def _get_cogs_price_unit(self, quantity=0):
        """
        Override: calcula el precio unitario de COGS usando la valoración de la
        compañía padre cuando el movimiento pertenece a una branch con categoría
        de producto marcada como 'shared_to_branches'.

        Cuando una sucursal factura un producto compartido, el costo debe reflejar
        el inventario real de la compañía padre, no el de la branch (que no posee
        stock físico propio para esos productos).

        La diferencia entre el costo del padre y el de la branch (si existe) NO se
        registra acá: la calcula y asienta account_move._get_cogs_lines_vals
        llamando a _get_inventory_cost_difference, para evitar depender de
        side-effects de contexto entre llamadas.

        :param quantity: cantidad en UOM del producto para calcular el costo total
        :return: precio unitario COGS en la moneda de la compañía
        """
        if len(self.product_id) > 1:
            # Recordset con múltiples productos: no se puede calcular un único precio
            return 0

        # La branch es la compañía de la factura, propagada por _get_cogs_value
        # vía contexto (puede no coincidir con la compañía de los moves).
        branch_context = self.env.context.get("branch_company")
        branch_company = self.env["res.company"].browse(branch_context) if branch_context else False
        if not branch_company:
            return self._get_native_cogs_price_unit()

        parent_company = branch_company.parent_id
        # Solo interceptar si hay padre y la categoría tiene 'shared_to_branches'
        # activo. shared_to_branches es company_dependent: se lee en el contexto del
        # PADRE (fuente de verdad), no de la branch, donde puede no estar seteado.
        if not parent_company or self.product_id.categ_id._get_shared_valuation(parent_company) != "parent_stock":
            return self._get_native_cogs_price_unit()

        move_valued_qty = sum(m._get_valued_qty() for m in self)
        cogs_qty = quantity or move_valued_qty
        if not cogs_qty:
            # Sin cantidad, devolver el precio estándar del padre como referencia
            return self.product_id.sudo().with_company(parent_company).standard_price

        parent_price_unit, _branch_price_unit = self._get_branch_parent_unit_costs(
            branch_company, parent_company, quantity
        )
        # El COGS de la branch siempre se valúa al costo del PADRE.
        return parent_price_unit

    def _get_native_cogs_price_unit(self):
        # Same price the native account.move.line._get_cogs_value uses for these moves.
        return self._get_price_unit(include_consigned=True, product=self.product_id[:1])

    def _get_branch_parent_unit_costs(self, branch_company, parent_company, quantity=0):
        """
        Calcula el costo unitario del producto de estos moves desde la perspectiva
        del PADRE y de la BRANCH. Usado tanto para el COGS (toma el del padre) como
        para detectar la diferencia padre/branch a asentar.

        Asume un único producto en el recordset (el caller lo garantiza).

        :return: tupla (parent_price_unit, branch_price_unit) en moneda de compañía
        """
        product_parent = self.product_id.sudo().with_company(parent_company)
        product_branch = self.product_id.with_company(branch_company)

        # --- Costo unitario desde la perspectiva del PADRE ---
        if product_parent.cost_method == "fifo" or (
            product_parent.lot_valuated and product_parent.cost_method == "average"
        ):
            # FIFO o Average con lotes: buscar movimientos equivalentes en el padre
            # para calcular el costo ponderado por cantidad.
            # Start as sudo: the union keeps the env of the left recordset.
            parent_moves = self.env["stock.move"].sudo()
            for move in self:
                parent_moves |= move._get_parent_company_moves(parent_company)

            if parent_moves:
                parent_total_qty = sum(m._get_valued_qty() for m in parent_moves)
                if parent_total_qty:
                    parent_price_unit = sum(parent_moves.mapped("value")) / parent_total_qty
                else:
                    parent_price_unit = product_parent.standard_price
            else:
                parent_price_unit = product_parent.standard_price
        else:
            # Standard o Average sin lotes: precio estándar vigente del padre
            parent_price_unit = product_parent.standard_price

        # --- Costo unitario desde la perspectiva de la BRANCH ---
        if product_branch.cost_method == "fifo" or (
            product_branch.lot_valuated and product_branch.cost_method == "average"
        ):
            # FIFO/Average con lotes: valor acumulado de los moves de la branch
            # Signed value / signed qty, so deliveries and returns of the sale line net out.
            branch_price_unit = self._get_price_unit(product=self.product_id) or product_branch.standard_price
        else:
            branch_price_unit = product_branch.standard_price

        return parent_price_unit, branch_price_unit

    def _get_inventory_cost_difference(self, branch_company, parent_company, quantity=0):
        """
        Diferencia total (costo padre - costo branch) * cantidad, en moneda de
        compañía, para los moves de este recordset. Positiva cuando el costo del
        padre es mayor que el de la branch.

        :param quantity: cantidad facturada en la UoM del producto. Sin ella se usa
            la cantidad valorada de los moves.
        :return: float (0.0 si no hay cantidad o múltiples productos)
        """
        if not self or len(self.product_id) > 1:
            return 0.0

        move_valued_qty = sum(m._get_valued_qty() for m in self)
        cogs_qty = quantity or move_valued_qty
        if not cogs_qty:
            return 0.0

        # Unit costs come from every move of the line; only the total uses the invoiced quantity.
        parent_price_unit, branch_price_unit = self._get_branch_parent_unit_costs(branch_company, parent_company)
        return (parent_price_unit - branch_price_unit) * cogs_qty

    def _prepare_inventory_difference_lines(self, move, line, price_difference, diff_account):
        """
        Construye el par balanceado de líneas (display_type='cogs') que asienta la
        diferencia de costo padre/branch:

        - una línea contra la cuenta de diferencia de precio de la categoría;
        - otra contra la cuenta de valoración de stock del producto.

        El par suma cero en amount_currency (asiento balanceado). Con price_difference
        positivo (costo padre > branch): debita la cuenta de diferencia y acredita la
        de valoración.

        Nota contable: este asiento ajusta el residuo que queda en la cuenta de
        valoración/interim por valuar la entrega al costo de la branch y el COGS al
        costo del padre. La cuenta de diferencia es property_price_difference_account_id
        de la categoría. Validar el signo/cuentas contra el asiento esperado.
        """
        accounts = line.product_id.product_tmpl_id.get_product_accounts(fiscal_pos=move.fiscal_position_id)
        stock_account = accounts["stock_valuation"]
        qty = line.quantity or 1.0
        unit = price_difference / qty

        # The difference is in company currency, like the native COGS lines: it goes as balance.
        base_vals = move._get_cogs_common_vals(line)
        return [
            {**base_vals, "account_id": diff_account.id, "price_unit": unit, "balance": price_difference},
            {**base_vals, "account_id": stock_account.id, "price_unit": -unit, "balance": -price_difference},
        ]

    def _get_parent_company_moves(self, parent_company):
        """
        Busca los movimientos de stock equivalentes en la compañía padre para
        el producto de este move.

        Se usa para calcular el costo FIFO/Average del padre cuando la branch
        factura un producto compartido. La búsqueda intenta correlacionar el
        move de la branch con el movimiento de recepción del padre usando el
        origen del picking o la orden de venta como referencia cruzada.

        :param parent_company: recordset res.company de la compañía padre
        :return: recordset de stock.move de la compañía padre (puede ser vacío)
        """
        self.ensure_one()

        # Buscar movimientos de entrada completados del mismo producto en el padre
        domain = [
            ("product_id", "=", self.product_id.id),
            ("company_id", "=", parent_company.id),
            ("state", "=", "done"),
            ("is_in", "=", True),  # solo movimientos de entrada (recepciones, ajustes positivos)
        ]

        # Refinar la búsqueda usando referencias cruzadas cuando estén disponibles.
        # El origen del picking (ej. número de PO) o la orden de venta permiten
        # correlacionar movimientos de la branch con los del padre.
        if self.picking_id and self.picking_id.origin:
            domain.append(("picking_id.origin", "=", self.picking_id.origin))
        elif self.sale_line_id and self.sale_line_id.order_id:
            domain.append(("sale_line_id.order_id.name", "=", self.sale_line_id.order_id.name))

        # sudo() necesario porque la branch puede no tener acceso directo a los
        # moves de la compañía padre. Se limita a 10 resultados más recientes.
        parent_moves = self.env["stock.move"].sudo().search(domain, limit=10, order="date desc")

        return parent_moves
