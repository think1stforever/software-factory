import asyncio
import pathlib
import computer_use


def test_status_and_windows():
    st = computer_use.status()
    assert st["accessibility_trusted"] is True
    assert st["logical_screen"]["width"] > 0
    assert st["logical_screen"]["height"] > 0
    wins = computer_use.list_windows()
    assert isinstance(wins, list)
    assert len(wins) > 0


def test_screenshot_logical_and_grid(tmp_path: pathlib.Path):
    out = tmp_path / "shot.png"
    res = asyncio.run(computer_use.screenshot(path=str(out), grid=True))
    assert out.exists()
    assert res["saved_size"] == res["logical_screen"]


def test_run_entrypoint():
    res = asyncio.run(computer_use.run("status"))
    assert res["accessibility_trusted"] is True
