"""Task tracker — add / list / complete / agenda, on a temp vault."""
import core.tasks as tasks
import core.config as config


def _tmp_vault(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "load", lambda: {"vault_path": str(tmp_path), "notes_subdir": "claw"})


def test_add_list_complete_roundtrip(monkeypatch, tmp_path):
    _tmp_vault(monkeypatch, tmp_path)
    t = tasks.add("ship the brain rewrite", priority="high")
    assert t["text"] == "ship the brain rewrite" and t["priority"] == "high"
    assert len(tasks.open_tasks()) == 1
    done = tasks.complete("brain rewrite")
    assert done and done["text"] == "ship the brain rewrite"
    assert tasks.open_tasks() == []


def test_agenda_orders_overdue_then_today_then_priority(monkeypatch, tmp_path):
    _tmp_vault(monkeypatch, tmp_path)
    tasks.add("low thing", priority="low")
    tasks.add("urgent thing", priority="high")
    tasks.add("overdue thing", due="2000-01-01")
    body, n = tasks.agenda()
    assert n == 3
    assert body.index("overdue thing") < body.index("urgent thing") < body.index("low thing")


def test_agenda_empty(monkeypatch, tmp_path):
    _tmp_vault(monkeypatch, tmp_path)
    body, n = tasks.agenda()
    assert n == 0 and "clear" in body.lower()


def test_complete_no_match_returns_none(monkeypatch, tmp_path):
    _tmp_vault(monkeypatch, tmp_path)
    tasks.add("something specific")
    assert tasks.complete("totally unrelated words xyz") is None


def test_router_task_lane(monkeypatch, tmp_path):
    _tmp_vault(monkeypatch, tmp_path)
    from core import router
    assert router.classify("add a task: call the recruiter") == "tasks"
    assert router.classify("what's on my plate") == "tasks"
    r = router.answer("add a task: call the recruiter")
    assert r["route"] == "tasks" and "recruiter" in r["answer"]
