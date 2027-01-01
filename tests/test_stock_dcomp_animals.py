"""Saved animals behind a month-end DComp count."""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest

if not os.environ.get("DATABASE_URL", "").startswith("postgresql"):
    _fd, _DB_PATH = tempfile.mkstemp(prefix="stock-dcomp-animals-", suffix=".sqlite")
    os.close(_fd)
    os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from sqlalchemy import delete, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from services.database import (  # noqa: E402
    AppSetting,
    HerdInventory,
    StockAccrualFreeze,
    StockDcompAnimal,
    StockDcompCopy,
    StockDcompCount,
    get_engine,
    init_db,
)
from services.stock_accruals import capture_stock_dcomp, rebuild_stock_accrual_snapshots  # noqa: E402
from services.stock_dcomp_animals import (  # noqa: E402
    DECEMBER_CLOSED_MONTH,
    DECEMBER_COPY_SETTING,
    DECEMBER_INVENTORY_MONTH,
    dcomp_animals_csv,
    farm_from_inventory_filename,
    farms_missing_fillable_dcomp_copy,
    load_december_copy_from_inventory_file,
    save_december_dcomp_animals,
)

DEC_CAPTURED = dt.datetime(2027, 1, 1, 15, 14, 29, tzinfo=dt.timezone.utc)
JAN_IMPORTED = dt.datetime(2027, 1, 1, 15, 13, 23)
LATER_IMPORTED = dt.datetime(2027, 1, 2, 5, 0, 0)


def _inventory_csv(rows: list[dict[str, str]]) -> bytes:
    header = "ID,ETAG,BDAT,LACT,SBRD,RC,PEN,BNAME"
    lines = [header]
    for row in rows:
        lines.append(
            ",".join(
                [
                    row.get("ID", ""),
                    row.get("ETAG", ""),
                    row.get("BDAT", ""),
                    row.get("LACT", "0"),
                    row.get("SBRD", "H"),
                    row.get("RC", "5"),
                    row.get("PEN", "1"),
                    row.get("BNAME", "ALH"),
                ]
            )
        )
    # DairyComp inventory files end with a trailer row that processing drops.
    lines.append("TRAILER,,,,,,,")
    return ("\n".join(lines) + "\n").encode("windows-1252")


class StockDcompAnimalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.db = Session(get_engine())
        for model in (
            HerdInventory,
            StockAccrualFreeze,
            StockDcompAnimal,
            StockDcompCopy,
            StockDcompCount,
        ):
            self.db.execute(delete(model))
        self.db.execute(
            delete(AppSetting).where(AppSetting.key.startswith(DECEMBER_COPY_SETTING))
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _add_inventory(self, farm: str, animals: list[dict], imported_at: dt.datetime) -> None:
        self.db.add_all(
            HerdInventory(
                farm=farm,
                cow_id=item["cow_id"],
                etag=item["etag"],
                bdat=item.get("bdat"),
                lact=item.get("lact", 1),
                pen=item.get("pen", "1"),
                gender=item.get("gender", "Female"),
                category=item.get("category", "Dairy"),
                months_old=item.get("months_old"),
                bname=item.get("bname"),
                import_timestamp=imported_at,
            )
            for item in animals
        )
        self.db.commit()

    def _save_december_counts(self, farm: str, counts: dict[str, int]) -> None:
        for stock_group, animal_count in counts.items():
            self.db.add(
                StockDcompCount(
                    farm=farm,
                    stock_group=stock_group,
                    month_start=DECEMBER_INVENTORY_MONTH,
                    animal_count=animal_count,
                    captured_at=DEC_CAPTURED,
                )
            )
        self.db.commit()

    def _copy_count(self, farm: str, stock_group: str) -> int:
        return (
            self.db.scalar(
                select(func.count())
                .select_from(StockDcompAnimal)
                .where(StockDcompAnimal.farm == farm)
                .where(StockDcompAnimal.stock_group == stock_group)
                .where(StockDcompAnimal.month_start == DECEMBER_INVENTORY_MONTH)
            )
            or 0
        )

    def test_filename_accepts_browser_copy_name(self):
        self.assertEqual(farm_from_inventory_filename("SFRINV (3).CSV"), "SFR")
        self.assertEqual(farm_from_inventory_filename("ALHINV.CSV"), "ALH")
        self.assertIsNone(farm_from_inventory_filename("notes.csv"))

    def test_capture_saves_animals_that_add_up_to_the_count(self):
        self._add_inventory(
            "ALH",
            [
                {
                    "cow_id": "1",
                    "etag": "UK1",
                    "bdat": dt.date(2020, 1, 1),
                    "bname": "ALH",
                    "pen": "4",
                },
                {
                    "cow_id": "2",
                    "etag": "UK2",
                    "category": "Youngstock",
                    "lact": 0,
                    "bdat": dt.date(2026, 6, 1),
                    "bname": "CO",
                },
            ],
            JAN_IMPORTED,
        )
        written = capture_stock_dcomp(self.db, ["ALH"], DECEMBER_INVENTORY_MONTH)
        self.db.commit()
        self.assertEqual(written, 6)
        self.assertEqual(self._copy_count("ALH", "cows"), 1)
        self.assertEqual(self._copy_count("ALH", "youngstock"), 1)
        self.assertEqual(self._copy_count("ALH", "ys_0_12"), 1)
        cow = self.db.scalar(
            select(StockDcompAnimal).where(
                StockDcompAnimal.farm == "ALH",
                StockDcompAnimal.stock_group == "cows",
            )
        )
        self.assertEqual(cow.etag, "UK1")
        self.assertEqual(cow.bname, "ALH")
        self.assertEqual(cow.pen, "4")

    def test_later_inventory_does_not_change_a_saved_copy(self):
        self._add_inventory(
            "ALH",
            [{"cow_id": "1", "etag": "UK1", "bdat": dt.date(2020, 1, 1)}],
            JAN_IMPORTED,
        )
        capture_stock_dcomp(self.db, ["ALH"], DECEMBER_INVENTORY_MONTH)
        self.db.commit()
        self.db.execute(delete(HerdInventory))
        self._add_inventory(
            "ALH",
            [{"cow_id": "9", "etag": "UK9", "bdat": dt.date(2019, 1, 1)}],
            LATER_IMPORTED,
        )
        self.assertEqual(capture_stock_dcomp(self.db, ["ALH"], DECEMBER_INVENTORY_MONTH), 0)
        rebuild_stock_accrual_snapshots(self.db)
        self.db.commit()
        cow = self.db.scalar(
            select(StockDcompAnimal).where(
                StockDcompAnimal.farm == "ALH",
                StockDcompAnimal.stock_group == "cows",
            )
        )
        self.assertEqual(cow.etag, "UK1")
        self.assertEqual(self._copy_count("ALH", "cows"), 1)

    def test_first_rebuild_saves_december_from_held_january_inventory(self):
        self._add_inventory(
            "BNK",
            [
                {
                    "cow_id": "10",
                    "etag": "UKB1",
                    "category": "Youngstock",
                    "lact": 0,
                    "bdat": dt.date(2025, 1, 1),
                    "bname": "BNK",
                }
            ],
            JAN_IMPORTED,
        )
        self._save_december_counts(
            "BNK",
            {
                "cows": 0,
                "youngstock": 1,
                "ys_0_12": 0,
                "ys_12_plus": 1,
                "beef": 0,
                "dairy_bull": 0,
            },
        )
        result = save_december_dcomp_animals(self.db)
        self.db.commit()
        self.assertEqual(result["saved"], ["BNK"])
        self.assertEqual(self._copy_count("BNK", "ys_12_plus"), 1)
        animal = self.db.scalar(
            select(StockDcompAnimal).where(
                StockDcompAnimal.farm == "BNK",
                StockDcompAnimal.stock_group == "ys_12_plus",
            )
        )
        self.assertEqual(animal.etag, "UKB1")

    def test_rebuild_saves_nothing_when_inventory_has_moved_on(self):
        self._add_inventory(
            "ALH",
            [{"cow_id": "1", "etag": "UK1", "bdat": dt.date(2020, 1, 1)}],
            LATER_IMPORTED,
        )
        self._save_december_counts(
            "ALH",
            {
                "cows": 1,
                "youngstock": 0,
                "ys_0_12": 0,
                "ys_12_plus": 0,
                "beef": 0,
                "dairy_bull": 0,
            },
        )
        result = save_december_dcomp_animals(self.db)
        self.db.commit()
        self.assertEqual(result["saved"], [])
        self.assertIn("ALH", result["skipped"])
        self.assertEqual(self._copy_count("ALH", "cows"), 0)

    def test_file_load_saves_matching_groups_without_changing_inventory(self):
        self._add_inventory(
            "ALH",
            [{"cow_id": "9", "etag": "LATER", "bdat": dt.date(2018, 1, 1)}],
            LATER_IMPORTED,
        )
        self._add_inventory(
            "BNK",
            [{"cow_id": "8", "etag": "LATERB", "bdat": dt.date(2018, 1, 1)}],
            LATER_IMPORTED,
        )
        self._save_december_counts(
            "ALH",
            {
                "cows": 1,
                "youngstock": 1,
                "ys_0_12": 1,
                "ys_12_plus": 0,
                "beef": 0,
                "dairy_bull": 0,
            },
        )
        self._save_december_counts(
            "BNK",
            {
                "cows": 1,
                "youngstock": 0,
                "ys_0_12": 0,
                "ys_12_plus": 0,
                "beef": 0,
                "dairy_bull": 0,
            },
        )
        before = {
            (row.farm, row.etag, row.import_timestamp)
            for row in self.db.scalars(select(HerdInventory)).all()
        }
        content = _inventory_csv(
            [
                {
                    "ID": "1",
                    "ETAG": "UKALH",
                    "BDAT": "01/01/20",
                    "LACT": "2",
                    "BNAME": "ALH",
                    "PEN": "3",
                },
                {
                    "ID": "2",
                    "ETAG": "UKYS",
                    "BDAT": "01/06/26",
                    "LACT": "0",
                    "SBRD": "H",
                    "RC": "0",
                    "BNAME": "CO",
                },
                {
                    "ID": "3",
                    "ETAG": "UKBNK",
                    "BDAT": "01/01/19",
                    "LACT": "3",
                    "BNAME": "BNK",
                },
            ]
        )
        result = load_december_copy_from_inventory_file(
            self.db,
            filename="ALHINV.CSV",
            file_bytes=content,
        )
        self.db.commit()
        saved_groups = {(item["farm"], item["stock_group"]) for item in result["saved"]}
        self.assertIn(("ALH", "cows"), saved_groups)
        self.assertIn(("BNK", "cows"), saved_groups)
        self.assertEqual(self._copy_count("ALH", "cows"), 1)
        self.assertEqual(self._copy_count("BNK", "cows"), 1)
        alh = self.db.scalar(
            select(StockDcompAnimal).where(
                StockDcompAnimal.farm == "ALH",
                StockDcompAnimal.stock_group == "cows",
            )
        )
        self.assertEqual(alh.etag, "UKALH")
        self.assertEqual(alh.bname, "ALH")
        after = {
            (row.farm, row.etag, row.import_timestamp)
            for row in self.db.scalars(select(HerdInventory)).all()
        }
        self.assertEqual(before, after)

        again = load_december_copy_from_inventory_file(
            self.db,
            filename="ALHINV.CSV",
            file_bytes=content,
        )
        self.db.commit()
        self.assertEqual(again["saved"], [])
        self.assertTrue(all(item["reason"] == "already_saved" for item in again["skipped"]))
        self.assertEqual(self._copy_count("ALH", "cows"), 1)

    def test_file_load_skips_a_group_whose_total_does_not_match(self):
        self._save_december_counts(
            "SFR",
            {
                "cows": 5,
                "youngstock": 0,
                "ys_0_12": 0,
                "ys_12_plus": 0,
                "beef": 0,
                "dairy_bull": 0,
            },
        )
        content = _inventory_csv(
            [
                {
                    "ID": "1",
                    "ETAG": "UKSFR",
                    "BDAT": "01/01/20",
                    "LACT": "2",
                    "BNAME": "",
                }
            ]
        )
        result = load_december_copy_from_inventory_file(
            self.db,
            filename="SFRINV (3).CSV",
            file_bytes=content,
        )
        self.db.commit()
        self.assertEqual(result["source_farm"], "SFR")
        cows = [item for item in result["skipped"] if item["stock_group"] == "cows"]
        self.assertEqual(cows[0]["reason"], "mismatch")
        self.assertEqual(self._copy_count("SFR", "cows"), 0)
        self.assertEqual(self._copy_count("SFR", "youngstock"), 0)
        self.assertIn("SFR Cows was not saved", result["message"])
        self.assertIn("file has 1", result["message"])
        self.assertIn("December DComp count is 5", result["message"])
        self.assertIn("1 January inventory file", result["message"])

    def test_upload_row_lists_frozen_december_farms_still_missing_a_copy(self):
        self._save_december_counts(
            "SFR",
            {
                "cows": 1,
                "youngstock": 0,
                "ys_0_12": 0,
                "ys_12_plus": 0,
                "beef": 0,
                "dairy_bull": 0,
            },
        )
        self.db.add(
            StockDcompCount(
                farm="COF",
                stock_group="cows",
                month_start=dt.date(2026, 12, 1),
                animal_count=4,
                captured_at=DEC_CAPTURED,
            )
        )
        self.db.add(
            StockAccrualFreeze(
                farm="SFR",
                stock_group="cows",
                month_start=DECEMBER_CLOSED_MONTH,
                status="frozen",
                adjustment=0,
                requested_at=DEC_CAPTURED,
                frozen_at=DEC_CAPTURED,
            )
        )
        self.db.add(
            StockAccrualFreeze(
                farm="COF",
                stock_group="cows",
                month_start=dt.date(2026, 11, 1),
                status="frozen",
                adjustment=0,
                requested_at=DEC_CAPTURED,
                frozen_at=DEC_CAPTURED,
            )
        )
        self.db.commit()
        self.assertEqual(farms_missing_fillable_dcomp_copy(self.db), ["SFR"])

    def test_csv_download_lists_saved_animals(self):
        self._add_inventory(
            "ALH",
            [{"cow_id": "1", "etag": "UK1", "bdat": dt.date(2020, 1, 1), "pen": "7"}],
            JAN_IMPORTED,
        )
        capture_stock_dcomp(self.db, ["ALH"], DECEMBER_INVENTORY_MONTH)
        self.db.commit()
        csv_text = dcomp_animals_csv(
            self.db,
            farms=["ALH"],
            stock_group="cows",
            closed_month=dt.date(2026, 12, 1),
        )
        self.assertIsNotNone(csv_text)
        self.assertIn("ear_tag", csv_text)
        self.assertIn("UK1", csv_text)
        missing = dcomp_animals_csv(
            self.db,
            farms=["ALH"],
            stock_group="beef",
            closed_month=dt.date(2026, 11, 1),
        )
        self.assertIsNone(missing)


if __name__ == "__main__":
    unittest.main()
