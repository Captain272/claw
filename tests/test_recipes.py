"""Recipes — procedural memory: save a solved procedure, recall it next time."""
import core.recipes as recipes
import core.config as config


def _vault(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "load", lambda: {"vault_path": str(tmp_path), "notes_subdir": "claw"})


def test_save_and_recall(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    recipes.save("post to LinkedIn", "user wants to post on LinkedIn",
                 "1. open_app linkedin\n2. click Start a post\n3. type_text the post\n4. click Post")
    hits = recipes.find("can you post this on my linkedin")
    assert hits and hits[0]["name"] == "post to LinkedIn"
    assert "Start a post" in hits[0]["steps"]


def test_update_in_place_not_duplicate(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    recipes.save("open mail", "check mail", "1. open_app Mail")
    recipes.save("open mail", "check mail", "1. open_app Mail\n2. click Inbox")
    assert len(recipes.all_recipes()) == 1
    assert "Inbox" in recipes.all_recipes()[0]["steps"]


def test_find_returns_nothing_for_unrelated(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    recipes.save("post to LinkedIn", "post on LinkedIn", "1. open_app linkedin")
    assert recipes.find("what is the weather in tokyo") == []


def test_save_needs_name_and_steps(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    assert recipes.save("", "x", "steps") is None
    assert recipes.save("name", "x", "") is None


def test_pitfalls_saved_and_found_separately(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    recipes.save("post to LinkedIn", "post on LinkedIn", "1. open_app linkedin")
    recipes.save_pitfall("LinkedIn post box", "posting on LinkedIn",
                         "the editor is contenteditable, not an input — use web_type, "
                         "clicking Post too fast posts it empty; verify text first")
    # recipes and pitfalls live in different stores
    assert len(recipes.all_recipes()) == 1 and len(recipes.all_pitfalls()) == 1
    pits = recipes.find_pitfalls("help me post on linkedin")
    assert pits and "contenteditable" in pits[0]["steps"]
    # a recipe query does not return pitfalls and vice-versa
    assert all("contenteditable" not in r["steps"] for r in recipes.find("post on linkedin"))


def test_pitfall_needs_name_and_avoid(monkeypatch, tmp_path):
    _vault(monkeypatch, tmp_path)
    assert recipes.save_pitfall("", "x", "avoid this") is None
    assert recipes.save_pitfall("name", "x", "") is None
