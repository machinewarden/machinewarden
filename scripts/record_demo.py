"""Regenerate docs/console.png and the frames for docs/console-demo.gif.

Runs the simulator, gateway and console in one process, drives the same calls an
AI agent makes over MCP, and captures the console with headless Chromium.

    pip install playwright && playwright install chromium
    python scripts/record_demo.py out/ --frames
    # then: ffmpeg -framerate 3 -i out/frames/f%04d.png -vf "scale=1000:-1" docs/console-demo.gif
"""

import asyncio
import shutil
import sys
import tempfile
import time
from pathlib import Path

import uvicorn
from playwright.async_api import async_playwright

from machinewarden.config import load_policy
from machinewarden.console import create_app
from machinewarden.gateway import Gateway
from machinewarden.sim import Line, run_plant

REPO = Path(__file__).resolve().parents[1]
OUT = Path(sys.argv[1])
FRAMES = "--frames" in sys.argv
OPC, MB, WEB = 4851, 5031, 8091


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    data = Path(tempfile.mkdtemp())
    policy = load_policy(REPO / "examples/policy.yaml")
    policy.sources["line1_plc"].endpoint = f"opc.tcp://127.0.0.1:{OPC}/"
    policy.sources["line1_modbus"].host = "127.0.0.1"
    policy.sources["line1_modbus"].port = MB
    policy.storage.path = str(data)
    policy.history.poll_seconds = 1.0
    policy.limits.reads_per_minute = 1000

    line = Line(period=180, seed=11)
    ready = asyncio.Event()
    plant = asyncio.create_task(run_plant(OPC, MB, tick=0.5, ready=ready, line=line))
    await ready.wait()
    gw = Gateway(policy, client_name="claude-desktop")
    await gw.start()
    server = uvicorn.Server(uvicorn.Config(create_app(policy), host="127.0.0.1", port=WEB, log_level="warning"))
    web = asyncio.create_task(server.serve())

    print("warming up history...", flush=True)
    await asyncio.sleep(40)

    frames: list[bytes] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport={"width": 1280, "height": 760}, device_scale_factor=1)
        await page.goto(f"http://127.0.0.1:{WEB}/")
        await page.wait_for_timeout(2500)

        stop = asyncio.Event()

        async def capture():
            while not stop.is_set():
                frames.append(await page.screenshot(type="png"))
                await asyncio.sleep(0.5)

        cap = asyncio.create_task(capture()) if FRAMES else None
        t0 = time.monotonic()

        async def at(sec):
            await asyncio.sleep(max(0, sec - (time.monotonic() - t0)))

        # The scripted agent session (same calls Claude makes through MCP).
        await at(1); await gw.list_assets()
        await at(2.5); await gw.read_tags(["line1.running", "line1.conveyor.speed", "line1.motor.temp",
                                           "line1.motor.current", "line1.fault_code"])
        await at(5); await gw.propose_write("line1.conveyor.setpoint", 28, "operator asked for more throughput")
        await at(8); await gw.propose_write("line1.conveyor.setpoint", 45, "go faster")
        await at(9); line.t = (line.t // line.period) * line.period + line.period - 54  # jam starts building
        await at(11); await gw.read_tags(["line1.secret.recipe"])
        await at(21); await gw.get_active_alarms()
        await at(23.5); await gw.get_event_context(at="-20s", minutes_before=2, minutes_after=1, asset="line1")
        await at(29)
        await page.screenshot(path=str(OUT / "console.png"))
        stop.set()
        if cap:
            await cap
        await browser.close()

    if FRAMES:
        fdir = OUT / "frames"
        shutil.rmtree(fdir, ignore_errors=True)
        fdir.mkdir()
        for i, f in enumerate(frames):
            (fdir / f"f{i:04d}.png").write_bytes(f)
        print(f"{len(frames)} frames", flush=True)

    server.should_exit = True
    await web
    await gw.stop()
    gw.close()
    plant.cancel()


asyncio.run(main())
