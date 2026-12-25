import json
import subprocess
import sys

import pytest

from scripts.calibrate_languages import analyze


def test_offset_reports_recall_and_extra_passes_separately():
    rows = [{"language": "fr", "english_similarity": a, "native_similarity": b}
            for a, b in [(0.36, .34), (.4, .37), (.2, .33)]]
    result = analyze(rows, min_pairs=3)["languages"]["fr"]
    assert result["missed_english_pass"] == 1
    assert result["remaining_missed_english_pass"] == 0
    assert result["additional_native_pass"] == 2
    assert result["enough_pairs"] and not result["deployment_ready"]


@pytest.mark.parametrize("value", ["nan", "inf", 1.1, -1.1])
def test_invalid_cosine_is_rejected(value):
    with pytest.raises(ValueError):
        analyze([dict(language="fr", english_similarity=value, native_similarity=.3)])


def test_cli_roundtrip(tmp_path):
    source = tmp_path / "pairs.csv"
    source.write_text("language,english_similarity,native_similarity\nfr,0.4,0.38\n", encoding="utf-8")
    output = tmp_path / "report.json"
    subprocess.run([sys.executable, "-m", "scripts.calibrate_languages", str(source), "--output", str(output)], check=True)
    result = json.loads(output.read_text())
    assert result["languages"]["fr"]["pairs"] == 1
    assert result["languages"]["fr"]["enough_pairs"] is False
