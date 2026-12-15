/* Orders Home issues by farm, then by category.

   groupIssuesByFarm(grouped, categories, farmOrder)
     grouped     { milk: [...], fertility: [...], health: [...] }
     categories  [["Production", "milk"], ["Fertility", "fertility"], ["Health", "health"]]
     farmOrder   ["ALH", "BNK", "SFR", "PRK", "COF"]

   Returns [{ farm, name, category, title, items }] with empty groups left out.
   An issue belongs to a farm when its farm text is that code or starts with it
   ("ALH beef calves"). Everything else (Sire, Farms, Youngstock, Dairy calves)
   follows the farms under "Herd-wide". */
(function (root) {
  const HERD_WIDE = "Herd-wide";

  function issueFarmCode(farm, farmOrder) {
    const first = String(farm || "").trim().split(/\s+/)[0].toUpperCase();
    return farmOrder.includes(first) ? first : null;
  }

  function groupIssuesByFarm(grouped, categories, farmOrder) {
    const farms = (farmOrder || []).map((code) => String(code).toUpperCase());
    const groups = [];
    farms.concat([null]).forEach((farm) => {
      categories.forEach(([category, name]) => {
        const items = (grouped[name] || []).filter(
          (issue) => issueFarmCode(issue && issue.farm, farms) === farm,
        );
        if (!items.length) return;
        groups.push({
          farm,
          name,
          category,
          title: `${farm || HERD_WIDE} ${category}`,
          items,
        });
      });
    });
    return groups;
  }

  root.groupIssuesByFarm = groupIssuesByFarm;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { groupIssuesByFarm, issueFarmCode };
  }
})(typeof window !== "undefined" ? window : globalThis);
