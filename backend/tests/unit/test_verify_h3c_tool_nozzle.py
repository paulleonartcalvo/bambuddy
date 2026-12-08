"""Verification (not for upstream as is): does the queue catch an H3C job whose
filament is mapped to a slot whose PrintTool has the wrong nozzle size?

Setup copied from the real printer and the real job (2026-12-07):
- _verify/h3c_status_live.json: GET /printers/1/status of the H3C. Rack position
  0 (slot 1's PrintTool) holds a 0.2 HS01 nozzle with black PLA Basic (GFA00),
  positions 1-5 hold 0.4, 6 a 0.6, 7 a 0.4 HT01, 8 a 0.8. The carriage holds the 0.2.
- _verify/caps_tabs_v5_h3c.gcode.3mf: the queued job, sliced for 0.4 with one
  filament, black PLA Basic (GFA00).
- The queue mapped it to tray 28 = AMS 3H slot 1, the only slot with black PLA.

On the H3C AMS 3H slot N feeds PrintTool N through its own PTFE tube, so that
filament can only print through the 0.2 nozzle.
"""

import json
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import backend.app.models  # noqa: F401 - populate Base.metadata
import backend.app.services.print_scheduler as scheduler_module
from backend.app.core.database import Base
from backend.app.models.archive import PrintArchive
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.services.print_scheduler import (
    PrintScheduler,
    _installed_nozzle_diameters,
    _nozzle_mismatch_message,
    _rack_nozzle_diameters,
)
from backend.app.utils.printer_models import is_nozzle_rack_model
from backend.tests._fixtures.background_tasks import discarding_spawn_patch

HERE = Path(__file__).resolve().parent.parent / "_verify"
LIVE = json.loads((HERE / "h3c_status_live.json").read_text())
JOB = HERE / "caps_tabs_v5_h3c.gcode.3mf"


def _live_status():
    """PrinterState-shaped namespace built from the live REST status."""
    return SimpleNamespace(
        nozzles=[SimpleNamespace(**n) for n in LIVE["nozzles"]],
        nozzle_rack=LIVE["nozzle_rack"],
        nozzle_info=LIVE.get("nozzle_info"),
        state="IDLE",
        raw_data={"ams": LIVE.get("ams", [])},
        ams=LIVE.get("ams", []),
    )


def test_the_setup_is_what_the_report_says():
    rack = {e["addr_id"]: e for e in LIVE["nozzle_rack"]}
    # Slot 1's PrintTool (position 0) has the 0.2 and the black PLA Basic.
    assert rack[0]["nozzle_diameter"] == "0.2"
    assert rack[0]["filament_id"] == "GFA00"
    assert all(rack[p]["nozzle_diameter"] == "0.4" for p in (1, 2, 3, 4, 5))
    # The only loaded AMS slot is slot 1 (tray id 0 -> global 28) with GFA00.
    loaded = [t for t in LIVE["ams"][0]["tray"] if t.get("tray_type")]
    assert [(t["id"], t["tray_info_idx"]) for t in loaded] == [(0, "GFA00")]


def test_pre_dispatch_guard_passes_a_0_4_job_on_this_printer():
    status = _live_status()
    installed = _installed_nozzle_diameters(status)
    rack = _rack_nozzle_diameters(status)
    print("installed", installed, "rack", rack)
    # The guard only asks "is a 0.4 reachable anywhere", and five tools have one.
    assert _nozzle_mismatch_message(0.4, installed, rack) is None


def test_the_per_filament_rack_picker_does_not_run_for_the_h3c():
    assert is_nozzle_rack_model("H3C") is False
    assert is_nozzle_rack_model("N10") is False
    assert is_nozzle_rack_model("H2C") is True


@pytest.fixture
async def h3c_case(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    base_dir = tmp_path / "case"
    archive_rel = Path("archives") / "caps_tabs_v5_h3c.gcode.3mf"
    archive_abs = base_dir / archive_rel
    archive_abs.parent.mkdir(parents=True, exist_ok=True)
    archive_abs.write_bytes(JOB.read_bytes())

    async with session_maker() as db:
        printer = Printer(name="Bambu H3C", serial_number="SN-H3C", ip_address="127.0.0.1", access_code="ac", model="H3C")
        db.add(printer)
        await db.flush()
        archive = PrintArchive(
            printer_id=printer.id,
            filename=archive_rel.name,
            file_path=str(archive_rel),
            file_size=archive_abs.stat().st_size,
            nozzle_diameter=0.4,
            status="completed",
        )
        db.add(archive)
        await db.flush()
        item = PrintQueueItem(
            printer_id=printer.id,
            archive_id=archive.id,
            status="pending",
            plate_id=1,
            ams_mapping=json.dumps([28]),
            bed_levelling="on",
            flow_cali="off",
            vibration_cali=False,
            layer_inspect=False,
            timelapse=False,
            use_ams=True,
            nozzle_offset_cali="on",
            manual_start=False,
        )
        db.add(item)
        await db.commit()
        ctx = SimpleNamespace(
            session_maker=session_maker,
            base_dir=base_dir,
            queue_item_id=item.id,
            start_print=MagicMock(return_value=True),
            upload=AsyncMock(return_value=True),
            failed=AsyncMock(),
        )
    try:
        yield ctx
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_dispatch_sends_the_0_4_job_to_slot_1_whose_tool_has_the_0_2(h3c_case):
    ctx = h3c_case
    scheduler = PrintScheduler()
    status = _live_status()
    patches = [
        patch.object(scheduler_module.settings, "base_dir", ctx.base_dir),
        patch("backend.app.services.print_scheduler.printer_manager.is_connected", MagicMock(return_value=True)),
        patch("backend.app.services.print_scheduler.printer_manager.get_status", MagicMock(return_value=status)),
        patch("backend.app.services.print_scheduler.printer_manager.start_print", ctx.start_print),
        patch("backend.app.services.print_scheduler.printer_manager.set_awaiting_plate_clear", MagicMock()),
        patch("backend.app.services.print_scheduler.upload_file_async", ctx.upload),
        patch("backend.app.services.print_scheduler.delete_file_async", AsyncMock(return_value=True)),
        patch("backend.app.services.print_scheduler.cache_3mf_download", MagicMock()),
        discarding_spawn_patch(),
        patch(
            "backend.app.services.print_scheduler.get_ftp_retry_settings", AsyncMock(return_value=(False, 0, 0, 1.0))
        ),
        patch("backend.app.services.notification_service.notification_service.on_queue_job_started", AsyncMock()),
        patch("backend.app.services.notification_service.notification_service.on_queue_job_failed", ctx.failed),
        patch("backend.app.services.mqtt_relay.mqtt_relay.on_queue_job_started", AsyncMock()),
        patch("backend.app.services.print_scheduler.ws_manager.send_queue_item_failed", AsyncMock()),
        patch.object(scheduler, "_preheat_and_soak", AsyncMock()),
        patch.object(scheduler, "_propagate_owner_to_printer_manager", AsyncMock()),
        patch.object(scheduler, "_power_off_if_needed", AsyncMock()),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        async with ctx.session_maker() as db:
            item = await db.get(PrintQueueItem, ctx.queue_item_id)
            await scheduler._start_print(db, item)

    async with ctx.session_maker() as db:
        item = await db.get(PrintQueueItem, ctx.queue_item_id)
    print("status", item.status, "error", item.error_message)
    print("start_print calls", ctx.start_print.call_args_list)
    # What a correct guard would do: fail the item before upload, naming slot 1's 0.2.
    # What happens: the item is not failed, the file is uploaded and the print is sent.
    assert item.status != "failed", item.error_message
    ctx.upload.assert_called_once()
    ctx.start_print.assert_called_once()
    kwargs = ctx.start_print.call_args.kwargs
    args = ctx.start_print.call_args.args
    assert kwargs.get("ams_mapping", args[3] if len(args) > 3 else None) == [28]
