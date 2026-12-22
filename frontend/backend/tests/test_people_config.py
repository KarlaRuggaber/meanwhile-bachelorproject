"""Real people are scored with fasl_config_people.json's C4 (sleep onset, no C4_F2 or C4_F5) and C1 (new F1 band), the
scripted personas with their own file in fasl_config_personas/ (the report's main variant, 22.12.)."""

import dataclasses
import json
from datetime import date

import pytest

from cmn_frontend import api, assistant, fasl
from cmn_frontend.export import export_dataset
from cmn_frontend.profiles import Profile, ProfileStore
from fixtures import DS, make_run

PEOPLE = {"C4": {"C4_F1_OnsetDelayFrom2200Min": {"w": 0.35, "bom": "", "mf": {"type": "tri", "lo": 100, "mid": 200,
                                                                              "hi": 1e9, "invert": False}}}}


def _cfg():
    return fasl.FaslConfig(M=14, N=6, theta=0.6, tau=1.0, core=["C1", "C2"],
                           criteria={"C1": {"F6_Fano": {"w": 1.0}}, "C4": {"C4_F2_WakeAfter0400Min": {"w": 0.65}}})


def test_person_config(tmp_path):
    path = tmp_path / "people.json"
    path.write_text(json.dumps(PEOPLE))
    cfg = _cfg()
    real = fasl.person_config(cfg, path)
    assert list(real.criteria["C4"]) == ["C4_F1_OnsetDelayFrom2200Min"] and real.criteria["C1"] == cfg.criteria["C1"]
    assert fasl.person_config(cfg, path, tmp_path / "personas", "gw_insomnia_a") is cfg     # no file: as before
    assert fasl.person_config(cfg, tmp_path / "missing.json") is cfg
    assert list(cfg.criteria["C4"]) == ["C4_F2_WakeAfter0400Min"]                     # not changed in place


def _persona_file(folder, name="gw_insomnia_a"):
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps({
        "M": 7, "N": 3, "theta": 0.9, "tau": 0.5, "core_symptoms": ["C1", "C2"], **PEOPLE,
        "C6": {"C6_F8_FirstActivityMin": {"w": 1.0, "bom": "", "mf": {"type": "tri", "lo": 300, "mid": 600, "hi": 1e9,
                                                                      "invert": False}}}}))
    return folder


def test_a_persona_is_scored_with_its_own_file(tmp_path):
    cfg = dataclasses.replace(_cfg(), core=["C2"])
    folder = _persona_file(tmp_path / "personas")
    own = fasl.person_config(cfg, None, folder, "gw_insomnia_a")
    assert own.core == ["C1", "C2"] and own.configured("C4") and own.configured("C6") and not own.configured("C1")
    assert (own.theta, own.N, own.M, own.tau) == (0.6, 6, 14, 1.0)                    # as the thesis config's
    assert fasl.person_config(cfg, None, folder, "gw_mdd_suicidality_a") is cfg      # no file for this one
    assert fasl.person_config(cfg, None, folder / "x", "../gw_insomnia_a") is cfg    # a name, never a path
    assert cfg.core == ["C2"]                                                         # not changed in place


def test_a_missing_file_is_warned_about_once(tmp_path, caplog):
    folder = _persona_file(tmp_path / "personas")
    with caplog.at_level("WARNING"):
        fasl.person_config(_cfg(), None, folder, "gw_insomnia_a")                      # its file is there
        fasl.person_config(_cfg(), None)                                               # no file configured
        assert not caplog.records
        for _ in range(2):
            fasl.person_config(_cfg(), None, folder, "gw_social_anxiety_a")
            fasl.person_config(_cfg(), tmp_path / "people.json")
    said = [r.getMessage() for r in caplog.records]
    assert len(said) == 2 and "gw_social_anxiety_a.json is missing" in said[0] and "people.json is missing" in said[1]


def test_the_repository_has_one_file_per_persona_with_the_reports_variant():
    from cmn_frontend.personas import PERSONAS
    from cmn_frontend.settings import REPO_ROOT
    app = REPO_ROOT / "app_pcap_to_dsm5" / "app"
    thesis = fasl.load_config(app / "fasl_config.json")
    assert {f.stem for f in (app / "fasl_config_personas").glob("*.json")} == set(PERSONAS)
    for persona in PERSONAS:
        cfg = fasl.load_config(app / "fasl_config_personas" / f"{persona}.json")
        assert [c for c in fasl.CRIT_KEYS if cfg.configured(c)] == ["C1", "C2", "C4", "C6", "C8"]
        assert cfg.core == ["C1", "C2"]
        assert "C4_F1_OnsetDelayFrom2200Min" in cfg.criteria["C4"] and "C4_F2_WakeAfter0400Min" not in cfg.criteria["C4"]
        assert (cfg.theta, cfg.N, cfg.M, cfg.tau) == (thesis.theta, thesis.N, thesis.M, thesis.tau)


def test_the_repository_file_is_c4_without_wake_and_night_checks_and_c1_with_a_new_f1_band():
    from cmn_frontend.settings import REPO_ROOT
    app = REPO_ROOT / "app_pcap_to_dsm5" / "app"
    raw = json.loads((app / "fasl_config_people.json").read_text())
    thesis = json.loads((app / "fasl_config.json").read_text())
    assert set(raw) == {"C1", "C4", "_calibration"}
    assert not {"C4_F2_WakeAfter0400Min", "C4_F5_NocturnalMicroSessionCount0106"} & set(raw["C4"])
    assert raw["C4"]["C4_F1_OnsetDelayFrom2200Min"]["w"] == 0.47
    assert set(raw["C1"]) == set(thesis["C1"])
    assert raw["C1"]["F1_DistinctSocial"]["mf"] != thesis["C1"]["F1_DistinctSocial"]["mf"]
    assert all(raw["C1"][m] == thesis["C1"][m] for m in raw["C1"] if m != "F1_DistinctSocial")


@pytest.fixture
def run(tmp_path):
    s = make_run(tmp_path)
    export_dataset(DS, s)
    people = tmp_path / "people.json"
    people.write_text(json.dumps(PEOPLE))
    s = dataclasses.replace(s, fasl_config_people=people, fasl_config_personas=tmp_path / "personas")
    ProfileStore(s).upsert(Profile("real", "Real", DS, all_devices=True))
    ProfileStore(s).upsert(Profile("scripted", "Scripted", DS, all_devices=True, persona="gw_insomnia_a"))
    return s


def test_timeline_scores_real_people_with_their_c4(run):
    cfg = fasl.load_config(run.fasl_config)
    real = api.build_timeline(ProfileStore(run).get("real"), run, cfg)
    scripted = api.build_timeline(ProfileStore(run).get("scripted"), run, cfg)
    assert list(real["criteria"]["C4"]) == ["C4_F1_OnsetDelayFrom2200Min"]
    assert scripted["criteria"]["C4"] == cfg.criteria["C4"] and "C4_F2_WakeAfter0400Min" in scripted["criteria"]["C4"]
    day = next(d for d in real["days"] if d["date"] == date(2026, 11, 8).isoformat())
    assert set((day.get("parts") or {}).get("C4", {})) <= {"C4_F1_OnsetDelayFrom2200Min"}
    ctx = assistant.build_context(real, cfg, False, {})
    assert "C4_F2_WakeAfter0400Min" not in json.dumps(ctx.get("criteria", ctx))


def test_timeline_scores_a_persona_with_its_own_file(run):
    _persona_file(run.personas_config)
    cfg = fasl.load_config(run.fasl_config)
    tl = api.build_timeline(ProfileStore(run).get("scripted"), run, cfg)
    assert tl["gate"]["params"]["core"] == ["C1", "C2"] and list(tl["criteria"]["C4"]) == ["C4_F1_OnsetDelayFrom2200Min"]
    assert set(tl["gate"]["phases"]["current"]["criteria"]) == {"C4", "C6"}
    assert api.for_person(tl)["baseline_stats"].keys() >= {k for k in tl["baseline_stats"] if k.startswith("C6_")}
    assert not any(k.startswith("C9_") for k in api.for_person(tl)["baseline_stats"])
    real = api.build_timeline(ProfileStore(run).get("real"), run, cfg)       # the others are untouched
    assert real["gate"]["params"]["core"] == cfg.core and not real["criteria"]["C6"]


def test_a_partly_recorded_day_does_not_score_the_network_count(run):
    cfg = fasl.load_config(run.fasl_config)
    real = api.build_timeline(ProfileStore(run).get("real"), run, cfg)
    scripted = api.build_timeline(ProfileStore(run).get("scripted"), run, cfg)
    day = lambda tl: next(d for d in tl["days"] if d["date"] == date(2026, 11, 8).isoformat())   # 08:00 to 23:00
    assert day(real)["parts"]["C1"]["F1_DistinctSocial"]["value"] is None             # real people: not scored
    assert day(scripted)["parts"]["C1"]["F1_DistinctSocial"]["value"] is not None     # the personas as before
    assert "F1_DistinctSocial" in day(real)["metrics"]                                 # still shown


def test_recorded_all_day_follows_the_gateway_not_the_devices():
    # quiet devices (airplane mode at night) still leave the gateway's 5-minute partitions: a full day
    assert api.recorded_all_day({"n_partitions": 288, "first_packet": "2026-11-08T07:00:00"})
    assert api.recorded_all_day({"n_partitions": 260})
    assert not api.recorded_all_day({"n_partitions": 126})                # recording started at 13:30, or today so far
    assert not api.recorded_all_day({})
