"""Sidebar navigation for Thomasson Farms Dashboard.

Add future submenus via the `children` list on any item.
Each item may include:
  permission: required page permission key (admins always pass)
  admin_only: only visible/accessible to admins
  any_permissions: visible when the user has any one of these keys
"""

from services.farms import HERD_FARM_OPTIONS


def _display_children() -> list[dict]:
    children = [
        {
            "id": f"display_{code.lower()}",
            "label": code,
            "endpoint": "room_display_farm",
            "endpoint_values": {"farm": code},
            "any_permissions": ["perm_display", "perm_milk_quality", "perm_events"],
        }
        for code in HERD_FARM_OPTIONS
    ]
    children.append(
        {
            "id": "display_ad",
            "label": "AD",
            "endpoint": "room_display_ad",
            "permission": "perm_ad",
        }
    )
    return children


NAV_ITEMS = [
    {
        "id": "home",
        "label": "Home",
        "endpoint": "home",
        "permission": "perm_home",
        "children": [],
    },
    {
        "id": "ad",
        "label": "AD Plant",
        "endpoint": "ad_daily",
        "permission": "perm_ad",
        "children": [
            {
                "id": "ad_dashboard",
                "label": "Dashboard",
                "endpoint": "ad_dashboard",
                "permission": "perm_ad",
            },
            {
                "id": "ad_enter",
                "label": "Enter Meter Readings",
                "endpoint": "ad_daily",
                "permission": "perm_ad",
            },
            {
                "id": "ad_enter_feeds",
                "label": "Enter Daily Feeds",
                "endpoint": "ad_enter_feeds",
                "permission": "perm_ad",
            },
            {
                "id": "ad_readings",
                "label": "Daily Readings",
                "endpoint": "ad_readings",
                "permission": "perm_ad",
            },
            {
                "id": "ad_feeds",
                "label": "Daily Feeds",
                "endpoint": "ad_feeds",
                "permission": "perm_ad",
            },
            {
                "id": "ad_costs",
                "label": "Costs",
                "endpoint": "ad_costs",
                "permission": "perm_ad",
            },
            {
                "id": "ad_parameters",
                "label": "Parameters",
                "endpoint": "ad_parameters",
                "permission": "perm_ad",
            },
        ],
    },
    {
        "id": "feed",
        "label": "Feed",
        "endpoint": "feed_rate",
        "permission": "perm_feed",
        "children": [
            {
                "id": "feed-rations",
                "label": "Feed %'s",
                "endpoint": "feed_rations",
                "permission": "perm_feed",
            },
            {
                "id": "feed-parameters",
                "label": "Parameters",
                "endpoint": "feed_parameters",
                "permission": "perm_feed",
            },
            {
                "id": "feed-rate",
                "label": "Feed Rate",
                "endpoint": "feed_rate",
                "permission": "perm_feed",
            },
            {
                "id": "feed-usage",
                "label": "Feed Usage",
                "endpoint": "feed_usage",
                "permission": "perm_feed",
            },
            {
                "id": "feed-operators",
                "label": "Operators",
                "endpoint": "feed_operators",
                "permission": "perm_feed",
            },
            {
                "id": "feed-dmi",
                "label": "Dry Matter Intake",
                "endpoint": "feed_dmi",
                "permission": "perm_feed",
            },
            {
                "id": "feed-cost-per-l",
                "label": "Cost per L",
                "endpoint": "feed_cost_per_l",
                "permission": "perm_feed",
            },
        ],
    },
    {
        "id": "office",
        "label": "Office",
        "endpoint": "office",
        "permission": "perm_office",
        "children": [
            {
                "id": "office_cattle_sales",
                "label": "Cattle Sales",
                "endpoint": "office_cattle_sales",
                "permission": "perm_office",
            },
            {
                "id": "office_sales_payments",
                "label": "Sales Payments",
                "endpoint": "office_sales_payments",
                "permission": "perm_office",
            },
            {
                "id": "office_fallen_stock_group",
                "label": "Fallen Stock",
                "endpoint": "office_fallen_stock",
                "permission": "perm_office",
                "children": [
                    {
                        "id": "office_fallen_stock",
                        "label": "Passports",
                        "endpoint": "office_fallen_stock",
                        "permission": "perm_office",
                    },
                    {
                        "id": "office_fallen_stock_invoices",
                        "label": "Invoices",
                        "endpoint": "office_fallen_stock_invoices",
                        "permission": "perm_office",
                    },
                ],
            },
            {
                "id": "office_stock_valuations",
                "label": "Stock Valuations",
                "endpoint": "office_stock_valuations",
                "permission": "perm_office",
            },
            {
                "id": "office_purchases",
                "label": "Purchases",
                "endpoint": "office_purchases",
                "permission": "perm_office",
            },
            {
                "id": "office_calf_reconciliation",
                "label": "Calf Allocation",
                "endpoint": "office_calf_reconciliation",
                "permission": "perm_office",
            },
            {
                "id": "office_sainsburys",
                "label": "Sainsbury's",
                "endpoint": "office_sainsburys_cof",
                "permission": "perm_office",
                "children": [
                    {
                        "id": "office_sainsburys_cof",
                        "label": "COF",
                        "endpoint": "office_sainsburys_cof",
                        "permission": "perm_office",
                    },
                ],
            },
            {
                "id": "office_tesco",
                "label": "Tesco",
                "endpoint": "office_tesco_bnk",
                "permission": "perm_office",
                "children": [
                    {
                        "id": "office_tesco_bnk",
                        "label": "BNK",
                        "endpoint": "office_tesco_bnk",
                        "permission": "perm_office",
                    },
                    {
                        "id": "office_tesco_sfr",
                        "label": "SFR",
                        "endpoint": "office_tesco_sfr",
                        "permission": "perm_office",
                    },
                    {
                        "id": "office_tesco_prk",
                        "label": "PRK",
                        "endpoint": "office_tesco_prk",
                        "permission": "perm_office",
                    },
                ],
            },
        ],
    },
    {
        "id": "parlours",
        "label": "Parlours",
        "endpoint": "milking_efficiency",
        "permission": "perm_parlours",
        "children": [
            {
                "id": "milking_efficiency",
                "label": "Milking Efficiency",
                "endpoint": "milking_efficiency",
                "permission": "perm_parlours",
            },
            {
                "id": "stall_issues",
                "label": "Stall Issues",
                "endpoint": "stall_issues",
                "permission": "perm_parlours",
            },
            {
                "id": "scatter_graphs",
                "label": "Scatter Graphs",
                "endpoint": "scatter_graphs",
                "permission": "perm_parlours",
            },
            {
                "id": "parlour_efficiency",
                "label": "Efficiency",
                "endpoint": "parlour_efficiency",
                "permission": "perm_parlours",
            },
        ],
    },
    {
        "id": "events",
        "label": "Events",
        "endpoint": "events",
        "permission": "perm_events",
        "children": [
            {"id": "events_calvings", "label": "Calvings", "endpoint": "events_calvings", "permission": "perm_events"},
            {"id": "events_births", "label": "Births", "endpoint": "events_births", "permission": "perm_events"},
            {"id": "events_sales", "label": "Sales", "endpoint": "events_sales", "permission": "perm_events"},
            {"id": "events_deaths", "label": "Deaths", "endpoint": "events_deaths", "permission": "perm_events"},
            {"id": "events_disease", "label": "Disease", "endpoint": "events_disease", "permission": "perm_events"},
            {"id": "events_hooftrimming", "label": "Hoof Trimming", "endpoint": "events_hooftrimming", "permission": "perm_events"},
            {"id": "events_breedings", "label": "Breedings", "endpoint": "events_breedings", "permission": "perm_events"},
            {"id": "events_total_protein", "label": "Total Protein", "endpoint": "events_total_protein", "permission": "perm_events"},
            {"id": "events_urine_ph", "label": "Urine PH", "endpoint": "events_urine_ph", "permission": "perm_events"},
            {"id": "events_weights", "label": "Weights", "endpoint": "events_weights", "permission": "perm_events"},
        ],
    },
    {
        "id": "fertility",
        "label": "Fertility",
        "endpoint": "fertility_monthly",
        "permission": "perm_events",
        "children": [
            {
                "id": "fertility_monthly",
                "label": "Monthly Conception",
                "endpoint": "fertility_monthly",
                "permission": "perm_events",
            },
            {
                "id": "fertility_sire",
                "label": "Sire Conception",
                "endpoint": "fertility_sire",
                "permission": "perm_events",
            },
            {
                "id": "fertility_technician",
                "label": "Technician Conception",
                "endpoint": "fertility_technician",
                "permission": "perm_events",
            },
            {
                "id": "fertility_pregnancy_rates",
                "label": "21-day Rates",
                "endpoint": "fertility_pregnancy_rates",
                "permission": "perm_events",
            },
        ],
    },
    {
        "id": "stock_inventory",
        "label": "Stock Inventory",
        "endpoint": "stock_inventory",
        "permission": "perm_stock",
        "children": [
            {"id": "stock_accruals", "label": "Stock Accruals", "endpoint": "stock_accruals", "permission": "perm_stock"},
            {"id": "stock_duplicate_animals", "label": "Duplicate Animals", "endpoint": "stock_duplicate_animals", "permission": "perm_stock"},
            {"id": "stock_heifer_inventory", "label": "Heifer Inventory", "endpoint": "stock_heifer_inventory", "permission": "perm_stock"},
            {"id": "stock_beef_inventory", "label": "Beef Inventory", "endpoint": "stock_beef_inventory", "permission": "perm_stock"},
            {"id": "stock_calves_due", "label": "Calves Due", "endpoint": "stock_calves_due", "permission": "perm_stock"},
            {"id": "stock_heifers_due", "label": "Heifers Due", "endpoint": "stock_heifers_due", "permission": "perm_stock"},
        ],
    },
    {
        "id": "milk_quality",
        "label": "Milk Quality",
        "endpoint": "milk_quality",
        "permission": "perm_milk_quality",
        "children": [
            {
                "id": "milk_quality_milk_per_cow",
                "label": "Milk per Cow",
                "endpoint": "milk_quality_milk_per_cow",
                "permission": "perm_milk_quality",
            },
            {
                "id": "milk_quality_collections_group",
                "label": "Collections",
                "endpoint": "milk_quality_collections",
                "permission": "perm_milk_quality",
                "children": [
                    {
                        "id": "milk_quality_collections",
                        "label": "Collections",
                        "endpoint": "milk_quality_collections",
                        "permission": "perm_milk_quality",
                    },
                    {
                        "id": "milk_quality_alh_reconcile",
                        "label": "ALH Reconcile",
                        "endpoint": "milk_quality_alh_reconcile",
                        "permission": "perm_milk_quality",
                    },
                    {
                        "id": "milk_quality_payments",
                        "label": "Payments",
                        "endpoint": "milk_quality_payments",
                        "permission": "perm_milk_quality",
                    },
                ],
            },
            {
                "id": "milk_quality_statements",
                "label": "Statements",
                "endpoint": "milk_quality_statements",
                "permission": "perm_milk_quality",
            },
        ],
    },
    {
        "id": "bcms",
        "label": "BCMS",
        "endpoint": "bcms_cts_reconcile",
        "permission": "perm_bcms",
        "children": [
            {
                "id": "bcms_cts_reconcile",
                "label": "CTS Reconcile",
                "endpoint": "bcms_cts_reconcile",
                "permission": "perm_bcms",
            },
            {
                "id": "bcms_record_movements",
                "label": "Record Movements",
                "endpoint": "bcms_record_movements",
                "permission": "perm_bcms",
            },
        ],
    },
    {
        "id": "sensehub",
        "label": "SenseHub",
        "endpoint": "sensehub",
        "permission": "perm_sensehub",
        "children": [
            {
                "id": "sensehub",
                "label": "Youngstock Health Report",
                "endpoint": "sensehub",
                "permission": "perm_sensehub",
            },
            {
                "id": "sensehub-recently-treated",
                "label": "Recently Treated Calves",
                "endpoint": "sensehub_recently_treated",
                "permission": "perm_sensehub",
            },
            {
                "id": "sensehub-unassigned",
                "label": "Calves Not Assigned",
                "endpoint": "sensehub_unassigned",
                "permission": "perm_sensehub",
            },
            {
                "id": "sensehub-tags-to-remove",
                "label": "Tags To Remove",
                "endpoint": "sensehub_tags_to_remove",
                "permission": "perm_sensehub",
            },
            {
                "id": "sensehub-reports",
                "label": "All reports",
                "endpoint": "sensehub_reports",
                "permission": "perm_sensehub",
            },
        ],
    },
    {
        "id": "genetics",
        "label": "Genetics",
        "endpoint": "genetics",
        "permission": "perm_genetics",
        "children": [
            {
                "id": "genetics_genomic_progress",
                "label": "Genomic Progress",
                "endpoint": "genetics_genomic_progress",
                "permission": "perm_genetics",
            },
            {
                "id": "genetics_bull_search",
                "label": "Bull Search",
                "endpoint": "genetics_bull_search",
                "permission": "perm_genetics",
            },
            {
                "id": "genetics_females",
                "label": "Females",
                "endpoint": "genetics_females",
                "permission": "perm_genetics",
            },
            {
                "id": "genetics_embryo_calves",
                "label": "Embryo Calves",
                "endpoint": "genetics_embryo_calves",
                "permission": "perm_genetics",
            },
            {
                "id": "genetics_flushes",
                "label": "Upcoming flushes",
                "endpoint": "genetics_flushes",
                "permission": "perm_genetics",
            },
            {
                "id": "genetics_frozen_stock",
                "label": "Frozen Stock",
                "endpoint": "genetics_frozen_stock",
                "permission": "perm_genetics",
            },
            {
                "id": "genetics_recipients",
                "label": "Implanted Embryos",
                "endpoint": "genetics_recipients",
                "permission": "perm_genetics",
            },
            {
                "id": "genetics_donor_results",
                "label": "Donor Results",
                "endpoint": "genetics_donor_results",
                "permission": "perm_genetics",
            },
        ],
    },
    {
        "id": "display",
        "label": "Display",
        "endpoint": "room_display",
        "any_permissions": ["perm_display", "perm_home"],
        "children": _display_children(),
    },
]


def parent_nav_id(active_nav: str) -> str | None:
    """Return the top menu id when a submenu page is active."""
    for item in NAV_ITEMS:
        if item["id"] == active_nav:
            return None
        for child in item.get("children") or []:
            if child["id"] == active_nav:
                return item["id"]
            for grandchild in child.get("children") or []:
                if grandchild["id"] == active_nav:
                    return item["id"]
    return None


def filter_nav_items(user) -> list[dict]:
    """Return nav items the current user may see."""
    from services.auth import user_has_permission, user_lands_on_display

    if user is None:
        return []

    display_home = user_lands_on_display(user)
    filtered: list[dict] = []
    for item in NAV_ITEMS:
        if item["id"] == "home" and display_home:
            continue
        if item.get("admin_only") and not user.is_admin:
            continue
        perm = item.get("permission")
        if perm and not user_has_permission(user, perm):
            continue
        item_any = item.get("any_permissions")
        if item_any and not any(user_has_permission(user, key) for key in item_any):
            continue

        children = []
        for child in item.get("children") or []:
            if child.get("admin_only") and not user.is_admin:
                continue
            child_perm = child.get("permission") or perm
            if child_perm and not user_has_permission(user, child_perm):
                continue
            any_perms = child.get("any_permissions")
            if any_perms and not any(user_has_permission(user, key) for key in any_perms):
                continue
            grandchildren = []
            for grandchild in child.get("children") or []:
                if grandchild.get("admin_only") and not user.is_admin:
                    continue
                grand_perm = grandchild.get("permission") or child_perm
                if grand_perm and not user_has_permission(user, grand_perm):
                    continue
                grandchildren.append(grandchild)
            children.append({**child, "children": grandchildren})

        if item["id"] == "display" and not children:
            continue
        filtered.append({**item, "children": children})
    # Display stays the last menu item, above the email and Sign out.
    display = [item for item in filtered if item["id"] == "display"]
    others = [item for item in filtered if item["id"] != "display"]
    return others + display
