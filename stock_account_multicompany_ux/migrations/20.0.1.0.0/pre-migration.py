import json
import logging

from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """The shared valuation goes from three options to two.

    - 'parent_cost' becomes 'group_cost', and the copies of the root's cost history are
      removed from its branches: they read it from the root.
    - 'parent_stock' becomes 'none': Odoo already takes the cost of the delivery. Its
      branches are marked so the valuation keeps counting their cost of goods sold on the
      company that delivered.
    """
    cr.execute("SELECT id, split_part(parent_path, '/', 1)::int FROM res_company")
    root_by_company = dict(cr.fetchall())

    cr.execute("SELECT id, shared_to_branches FROM product_category WHERE shared_to_branches IS NOT NULL")
    new_option = {"parent_cost": "group_cost", "parent_stock": "none"}
    parent_stock_roots = set()
    for categ_id, values in cr.fetchall():
        if not set(new_option) & set(values.values()):
            continue
        # The option is the one of the root: a branch only holds a copy.
        roots = {
            option: [int(c) for c, value in values.items() if value == option and root_by_company.get(int(c)) == int(c)]
            for option in new_option
        }
        parent_stock_roots.update(roots["parent_stock"])
        cr.execute(
            "UPDATE product_category SET shared_to_branches = %s WHERE id = %s",
            [json.dumps({c: new_option.get(value, value) for c, value in values.items()}), categ_id],
        )
        if roots["parent_cost"]:
            cr.execute(
                """
                DELETE FROM product_value pv
                 USING product_product pp, product_template pt, res_company c
                 WHERE pv.product_id = pp.id
                   AND pp.product_tmpl_id = pt.id
                   AND pv.company_id = c.id
                   AND c.parent_id IS NOT NULL
                   AND split_part(c.parent_path, '/', 1)::int = ANY(%s)
                   AND pv.move_id IS NULL
                   AND pv.lot_id IS NULL
                   AND pt.categ_id = %s
                """,
                [roots["parent_cost"], categ_id],
            )
            _logger.info("Category %s: %s cost history copies removed from the branches", categ_id, cr.rowcount)

    # Created here so the ORM does not suggest a value for the branches that exist.
    if not column_exists(cr, "res_company", "cogs_on_delivering_company"):
        cr.execute("ALTER TABLE res_company ADD COLUMN cogs_on_delivering_company boolean")
    cr.execute(
        """
        UPDATE res_company
           SET cogs_on_delivering_company = parent_id IS NOT NULL
                                      AND split_part(parent_path, '/', 1)::int = ANY(%s)
         WHERE cogs_on_delivering_company IS NULL
        """,
        [list(parent_stock_roots)],
    )
    _logger.info(
        "Branches that count the cost on the company that delivers, by root company: %s", sorted(parent_stock_roots)
    )
