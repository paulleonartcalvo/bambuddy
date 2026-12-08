Test and files for maziggy/bambuddy#3913 (H3C job dispatched to a tool with the wrong nozzle size).

- `backend/tests/unit/test_verify_h3c_tool_nozzle.py`: drop into a checkout of dev (written against a260ce270) with `backend/tests/_verify/` next to it.
- `backend/tests/_verify/h3c_status_live.json`: `GET /printers/1/status` of the H3C (serials and tag ids blanked). Rack: 0 = 0.2, 1-5 = 0.4, 6 = 0.6, 7 = 0.4 HT, 8 = 0.8.
- `backend/tests/_verify/caps_tabs_v5_h3c.gcode.3mf`: the queued job, sliced for 0.4, one filament (GFA00 black) mapped to tray 28 (slot 1, the 0.2 tool).
