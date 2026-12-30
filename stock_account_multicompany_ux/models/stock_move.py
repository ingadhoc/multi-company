from datetime import timedelta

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

        The core only looks for later deliveries of the receipt's own company, and replays
        them on the active one: the root replays the group's average. With FIFO every
        delivery takes from the group's stack, so it is replayed too.
        """
        res = super()._set_value(recompute_date=recompute_date, skip_check=skip_check)
        if skip_check:
            return res
        for (root, cost_method), moves in self._get_group_cost_moves().items():
            from_date = min([recompute_date, *moves.mapped("date")] if recompute_date else moves.mapped("date"))
            if cost_method == "fifo":
                moves._set_intra_group_fifo_value(root, at_move_date=bool(recompute_date))
                from_date = moves._get_group_fifo_replay_date(root, from_date)
            products = moves.product_id.sudo().with_company(root)
            # Also with deliveries of the receipt's own company: the core replays them on the
            # active company, which may not be the root.
            if products._get_group_outs(from_date):
                res |= products._correct_inventory_valuation(from_date)
            if cost_method == "fifo":
                # A delivery of a branch, on standard cost, does not update the cost.
                products._update_standard_price()
        return res

    def _set_group_produced_value(self):
        """mrp_account follows a corrected component up to what was produced with it, but not
        when the active company is a branch, on standard cost."""
        if "raw_material_production_id" not in self._fields:
            return
        productions = self.raw_material_production_id.filtered(lambda production: production.state == "done")
        produced = productions.move_finished_ids.filtered(lambda move: move.state == "done")
        if produced:
            produced._set_value(recompute_date=min(produced.mapped("date")))

    def _get_value_from_production(self, quantity):
        """mrp_account values what is produced only with average cost or FIFO: a branch is on
        standard cost, so the root's method decides."""
        company, root = self.company_id, self.company_id.root_id
        if (
            company != root
            and self.env.company != root
            and self.product_id.categ_id._get_shared_valuation(root) == "group_cost"
        ):
            return self.sudo().with_company(root)._get_value_from_production(quantity)
        return super()._get_value_from_production(quantity)

    def _set_intra_group_fifo_value(self, root, at_move_date=False):
        """A transfer inside the group takes nothing from the stack: it goes out at the
        group's cost, not at the one of the oldest units."""
        group_ids = root._get_cost_group().ids
        transfers = self.sudo().search(
            Domain("id", "in", self.filtered("is_out").ids) & self._get_intra_group_domain(group_ids)
        )
        for move in transfers:
            product = move.product_id.with_company(root)
            price = product._run_fifo(at_date=move.date)[0][product.id] if at_move_date else product.standard_price
            value = -price * move._get_valued_qty()
            if move.value != value:
                move.value = value
                move._update_accounting_entries()

    def _get_group_fifo_replay_date(self, root, from_date):
        """A receipt also gives its cost to the units any company sold without stock before it."""
        boundary = from_date - timedelta(seconds=1)
        for product in self.filtered("is_in").product_id.with_company(root)._with_group_cost_context():
            stack = product._get_fifo_stack(at_date=boundary, allow_negative=True)[0]
            from_date = min([from_date, *(move.date for move in stack if move.is_out)])
        return from_date

    def _get_group_cost_moves(self):
        """Done moves that change the group's cost, by root company and costing method: the
        receipts with average cost, and also the deliveries with FIFO."""
        by_root = {}
        for move in self.filtered(
            lambda m: (m.is_in or m.is_out) and m.state == "done" and not m.product_id.lot_valuated
        ):
            root = move.company_id.root_id
            if root == move.company_id and not root.child_ids:
                continue
            product = move.product_id.with_company(root)
            if product.categ_id._get_shared_valuation(root) != "group_cost":
                continue
            if product.cost_method != "fifo" and not (product.cost_method == "average" and move.is_in):
                continue
            by_root.setdefault((root, product.cost_method), self.browse())
            by_root[root, product.cost_method] |= move
        return by_root

    def _get_intra_group_domain(self, group_ids):
        """Moves between companies of the group: transfers, sales and purchases between them.

        A move belongs to one company and is chained to, or done with the partner of,
        another company of the group; or it goes through the inter-company transit with no
        partner; or it returns one of those. With a contact of a company the location
        decides: through the inter-company transit it is a transfer, otherwise a sale.
        """
        companies = self.env["res.company"].sudo().browse(group_ids)
        transit = self.env.ref("stock.stock_location_inter_company", raise_if_not_found=False)
        by_transit = Domain.FALSE
        if transit:
            by_transit = Domain("location_id", "child_of", transit.id) | Domain(
                "location_dest_id", "child_of", transit.id
            )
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
                        Domain("partner_id", "in", partner_ids),
                        Domain("picking_id.partner_id", "in", partner_ids),
                        by_transit
                        & (
                            Domain("partner_id.commercial_partner_id", "in", partner_ids)
                            | Domain("picking_id.partner_id.commercial_partner_id", "in", partner_ids)
                        ),
                    ]
                )
            )
        intra = Domain.OR(parts)
        if parts:
            intra |= (
                Domain("company_id", "in", companies.ids)
                & Domain("partner_id", "=", False)
                & (Domain("picking_id", "=", False) | Domain("picking_id.partner_id", "=", False))
                & by_transit
            )
        return intra | Domain("origin_returned_move_id", "any", intra)
