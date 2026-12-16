.. |company| replace:: ADHOC SA

.. |company_logo| image:: https://raw.githubusercontent.com/ingadhoc/maintainer-tools/master/resources/adhoc-logo.png
   :alt: ADHOC SA
   :target: https://www.adhoc.com.ar

.. |icon| image:: https://raw.githubusercontent.com/ingadhoc/maintainer-tools/master/resources/adhoc-icon.png

.. image:: https://img.shields.io/badge/license-AGPL--3-blue.png
   :target: https://www.gnu.org/licenses/agpl
   :alt: License: AGPL-3

====================================
Stock Account Multicompany Usability
====================================

Extends the stock integration for multi-company setups where a parent company has
one or more branch companies. Two independent features: **Shared Stock Valuation
to Branches**, where branches calculate COGS using the parent company's inventory
cost instead of their own to keep a single unified cost across the group; and
**Branch Stock**, which lets a user see where the group's stock is, without
changing the quantity on hand of their own company.

Features
--------

- **Shared Stock Valuation to Branches** (``product.category``): company-dependent
  selection, edited on the parent company and synced to its branches, with three
  options:

  - **Not shared**: the parent and each branch value their stock on their own.
  - **Stock on the parent**: for a parent company that keeps the stock and the
    purchases while its branches only invoice (for example, a branch to invoice in
    B). The parent's costing method, valuation and accounts are propagated to the
    branches, and their invoices take the cost of goods sold at the parent's cost.
    It can only be chosen while no branch has an active warehouse, and a branch
    cannot create or unarchive a warehouse while its parent uses it.
  - **Unified cost, stock on the branches**: every branch keeps stock in its own
    warehouses, valued at standard cost whatever the parent uses, with its own
    inventory valuation (periodic or perpetual). The cost is one for the whole
    group and is computed on the parent: with an average cost, Odoo's own average
    runs over the moves and the quantities of every company of the group, so a
    purchase or a landed cost of any company moves it. Transfers inside the group
    (chained moves, sales and purchases between its companies, and their returns)
    are left out: they do not change the cost, and the units in transit still
    count. The branches take the current cost, with no cost history of their own:
    a valuation at a date (closing, report) on a branch takes the group's cost at
    that date from the parent. It can only be chosen while every branch has an
    active warehouse; archiving the last warehouse of a branch shows a warning.
    It replaces "Parent's cost, stock on the branches" of 19.0, which the upgrade
    turns into this option.

- **Locked on branches**: while a category is shared, a branch cannot change what
  the parent sets (the costing method; with "Stock on the parent", also the
  valuation, the accounts and the stock journal), nor the cost of its products. To configure
  a branch on its own, set the field to "Not shared" on the parent company.

- **Branch-aware COGS price** (``stock.move``): ``_get_cogs_price_unit()``
  returns, when a branch generates COGS entries for a category with shared
  valuation, the cost of the parent company.
  Supports standard, average, and FIFO cost methods. For FIFO it looks up
  equivalent parent-company stock moves and weights their value by quantity;
  when none exist it falls back to the parent's standard price.

- **Branch-aware COGS value** (``account.move.line``): overrides
  ``_get_cogs_value()`` to apply the same parent-cost logic even when there are
  no associated stock moves (e.g. service products billed from a branch, or
  credit notes). With no stock moves, standard/average take the parent's
  standard price and FIFO is valued with ``product._get_fifo_value()`` in the
  parent company, same as standard Odoo. Also respects reversed-entry lines to
  avoid re-computing already-posted COGS. When the value of a stock move changes
  later, the posted COGS of a shared category is not recomputed with the branch
  cost (``_set_cogs()``).

- **Inventory difference lines** (``account.move``): overrides
  ``_get_cogs_lines_vals()`` to post the price
  difference between the branch cost and the parent cost to the appropriate
  inventory difference account when real-time valuation is active.

- **Accounting value per company** (``res.company.get_inventory_accounting_value``): the
  parent adds the branches' valuation entries only for "Stock on the parent"
  categories, and a branch leaves those out. With the other options each company
  books its own stock.

- **Branch Stock** (``stock.location``, ``stock.quant`` access restrictions): new privilege
  that lets a user read the locations and quants of the whole parent/branches scheme,
  so the stock detail breakdowns list every warehouse of the group even for companies
  the user cannot access. The **quantity on hand stays unchanged** — it keeps showing
  only the user's own companies, because it is scoped by the active companies and not
  by the access restrictions. The intent is that a salesperson sells from their own branch
  first and only checks the rest of the group when their own stock is not enough.

  Only **read** access is widened. Odoo's company restrictions on those two models keep
  governing write, create and unlink with their original strict domain, so the user
  cannot touch the other companies' records. Their read operation is turned off so
  that the restrictions above are the ones that apply, and ``uninstall_hook`` restores it.

Installation
============

To install this module, you need to:

#. Install ``account_multicompany_ux`` and ``stock_account`` (declared as
   dependencies; they are installed automatically).
#. Install this module.

.. note::
   The stock detail breakdowns themselves come from ``product_stock_by_location``
   (product list and kanban) and ``sale_stock_ux`` (sale order line). They are not
   dependencies: without them the privilege simply has nothing to widen.

Configuration
=============

#. On the **parent** company, open **Inventory → Configuration → Product
   Categories** and edit the category you want to share.
#. In the *Accounting* tab, enable **Shared Stock Valuation to
   Branches**.
#. Save. The module will immediately propagate the costing method and valuation
   type to all branches that the current user can access.

.. note::
   The **Shared Stock Valuation to Branches** field is only visible when
   multi-company mode is active and the current company is *not* a branch
   (i.e. it has no parent company).

To grant the **Branch Stock** privilege:

#. Open **Settings → Users & Companies → Users** and edit the user.
#. In the *Access Rights* tab, under **Supply Chain**, set **Branch Stock** to
   *All Branches*. The default, *Own company only*, keeps Odoo's native
   behaviour.

Bug Tracker
===========

Bugs are tracked on `GitHub Issues <https://github.com/ingadhoc/multi-company/issues>`_.

Credits
=======

Authors
~~~~~~~

* |company|
