import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from resources import test_recordings
from resources.test_recordings import prepare_output_dir, scan_recording

from magloop_vna.vna_scan_peter import FileDataSource, ScanState

RAW_DATA = Path(__file__).resolve().parent.parent / "test_data_raw"


def test_output_directory_removes_old_run_and_preserves_unrelated_files(
    tmp_path: Path,
) -> None:
    output = tmp_path / "test_data_output"
    old = output / "20261205_1120" / "001_recording"
    old.mkdir(parents=True)
    (old / "result.svg").write_text("old")
    unrelated = output / "important.txt"
    unrelated.write_text("keep")
    with pytest.raises(ValueError, match="Unexpected item"):
        prepare_output_dir(output)
    assert (old / "result.svg").exists()
    unrelated.unlink()
    prepare_output_dir(output)
    assert list(output.iterdir()) == []


def test_main_replaces_previous_plots_without_timestamp(
    tmp_path: Path, monkeypatch
) -> None:
    path = tmp_path / "flat.s1p"
    path.write_text("# HZ S RI R 50\n1500000 0.2 0\n30000000 0.2 0\n")
    output = tmp_path / "test_data_output"
    monkeypatch.setattr(test_recordings, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["test_recordings", str(path)])
    assert test_recordings.main() == 1
    result = output / "001_flat"
    assert result.is_dir()
    note = (result / "failed_note.md").read_text(encoding="utf-8")
    assert str(path) in note
    assert "resonance not found or lost" in note
    assert "initial_scan → initial_scan" in note
    (result / "obsolete.svg").write_text("old")
    assert test_recordings.main() == 1
    assert not (result / "obsolete.svg").exists()
    assert list(output.iterdir()) == [result]


@pytest.mark.parametrize(
    ("state", "frequency", "expected_reason"),
    [
        (ScanState.ZOOM_SCAN, None, "step limit reached"),
        (ScanState.GOOD_SCAN, None, "resonance frequency missing"),
        (ScanState.GOOD_SCAN, 7_100_000, None),
    ],
)
def test_main_records_failure_reason_only_for_unsuccessful_search(
    tmp_path: Path, monkeypatch, state, frequency, expected_reason
) -> None:
    path = tmp_path / "recording.s1p"
    path.touch()
    result = SimpleNamespace(
        state_before=ScanState.ZOOM_SCAN, state_after=state, f_res=frequency
    )
    monkeypatch.setattr(test_recordings, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["test_recordings", str(path)])
    monkeypatch.setattr(test_recordings, "scan_recording", lambda path, output_dir: [result])
    assert test_recordings.main() == (0 if expected_reason is None else 1)
    note = tmp_path / "test_data_output" / "001_recording" / "failed_note.md"
    if expected_reason is None:
        assert not note.exists()
    else:
        text = note.read_text(encoding="utf-8")
        assert expected_reason in text
        assert str(path) in text
        assert state.value in text


def test_main_does_not_delete_input_in_output_directory(
    tmp_path: Path, monkeypatch
) -> None:
    recording = tmp_path / "test_data_output" / "001_recording" / "input.s1p"
    recording.parent.mkdir(parents=True)
    recording.write_text("measurement")
    monkeypatch.setattr(test_recordings, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["test_recordings", str(recording)])
    with pytest.raises(SystemExit) as exc:
        test_recordings.main()
    assert exc.value.code == 2
    assert recording.read_text() == "measurement"


def test_output_directory_rejects_symlink(tmp_path: Path) -> None:
    target = tmp_path / "other"
    target.mkdir()
    (target / "important.txt").write_text("keep")
    output = tmp_path / "test_data_output"
    output.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        prepare_output_dir(output)
    assert (target / "important.txt").exists()


@pytest.mark.parametrize(
    ("name", "expected_hz"),
    [
        ("20261127_1632_tubby_unterkoppelt_29p0MHz.s1p", 29.045e6),
        ("20261127_1652_tubby_ueberkoppelt_5p6MHz.s1p", 5.65e6),
        ("20261127_1656_tubby_unterkoppelt_5p6MHz.s1p", 5.621e6),
        ("20261128_2037_tubby_unterkoppelt_1p8MHz.s1p", 1.841e6),
    ],
)
def test_recorded_resonance(name: str, expected_hz: float) -> None:
    path = RAW_DATA / name
    if not path.is_file():
        pytest.skip("recorded measurement not available")
    results = scan_recording(path)
    assert results[-1].state_before == ScanState.GOOD_SCAN
    assert results[-1].state_after == ScanState.GOOD_SCAN
    assert results[-1].f_res == pytest.approx(expected_hz, abs=5_000)


def test_file_data_source_finds_recording_by_name() -> None:
    name = "20261127_1656_tubby_unterkoppelt_5p6MHz.s1p"
    if not (RAW_DATA / name).is_file():
        pytest.skip("recorded measurement not available")
    assert FileDataSource(name).f_min_hz == FileDataSource(RAW_DATA / name).f_min_hz


def test_no_resonance_stops_and_saves_plot(tmp_path: Path) -> None:
    path = tmp_path / "flat.s1p"
    frequencies = np.linspace(1_500_000, 30_000_000, 100)
    path.write_text(
        "# HZ S RI R 50\n"
        + "".join(f"{frequency:.0f} 0.2 0\n" for frequency in frequencies)
    )
    output = tmp_path / "plots"
    results = scan_recording(path, output)
    assert len(results) == 1
    assert results[0].state_after == ScanState.INITIAL_SCAN
    assert results[0].f_res is None
    charts = list(output.glob("*_smith.svg"))
    assert len(charts) == 1
    diagnostic = list(output.glob("01_initial_scan_*pts_*_segments_phase.svg"))
    assert len(diagnostic) == 1
    assert "detrended" in diagnostic[0].read_text(encoding="utf-8")
    svg = charts[0].read_text(encoding="utf-8")
    assert 'id="live-s11"' in svg and 'id="live-swr"' in svg
    assert 'id="resonance-circle"' not in svg
    assert 'id="resonance-bandwidth-arc"' not in svg
    assert 'id="resonance-bandwidth-swr"' not in svg
    assert 'id="resonance-loaded-bandwidth-smith"' not in svg
    assert 'id="resonance-loaded-bandwidth-swr"' not in svg
    assert 'id="resonance-loaded-fill"' not in svg
    assert 'id="resonance-intrinsic-fill"' not in svg
    assert 'id="resonance-loaded-swr-fill"' not in svg
    assert 'id="resonance-intrinsic-swr-fill"' not in svg

    completed = subprocess.run(
        [sys.executable, "-m", "resources.test_recordings", "--no-plots", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "resonance not found or lost" in completed.stdout


def test_recording_saves_good_scan_and_smith_chart(tmp_path: Path) -> None:
    path = RAW_DATA / "20261127_1656_tubby_unterkoppelt_5p6MHz.s1p"
    if not path.is_file():
        pytest.skip("recorded measurement not available")
    results = scan_recording(path, tmp_path)
    assert results[-2].state_after == ScanState.GOOD_SCAN
    assert results[-1].state_before == ScanState.GOOD_SCAN
    assert results[-1].state_after == ScanState.GOOD_SCAN
    charts = sorted(tmp_path.glob("*_smith.svg"))
    assert len(charts) == len(results)
    diagnostic = sorted(tmp_path.glob("??_*_segments_phase.svg"))
    assert len(diagnostic) == len(results)
    assert len(list(tmp_path.glob("??_good_scan_11pts_1_segments_phase.svg"))) == 1
    assert len(list(tmp_path.glob("??_good_scan_11pts_1_segments_smith.svg"))) == 1
    assert not list(tmp_path.glob("*_website.svg"))
    assert not list(tmp_path.glob("*_circle.svg"))
    assert 'id="resonance-circle"' not in charts[0].read_text(encoding="utf-8")
    svg = charts[-1].read_text(encoding="utf-8")
    assert 'id="resonance-circle"' in svg
    assert 'id="resonance-swr"' in svg
    assert 'id="resonance-tuning-bar"' in svg


def test_good_scan_is_saved_when_search_reaches_step_limit(monkeypatch) -> None:
    path = RAW_DATA / "20261127_1656_tubby_unterkoppelt_5p6MHz.s1p"
    if not path.is_file():
        pytest.skip("recorded measurement not available")
    results = scan_recording(path)
    monkeypatch.setattr(test_recordings, "MAX_STEPS", len(results) - 1)
    limited = scan_recording(path)
    assert len(limited) == len(results)
    assert limited[-1].state_before == ScanState.GOOD_SCAN
    assert limited[-1].state_after == ScanState.GOOD_SCAN
