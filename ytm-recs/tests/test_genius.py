from ytm_recs.config import parse_env
from ytm_recs.genius import is_placeholder, pick_genius_artist


def test_parse_env():
    env = parse_env('# c\n\nA=1\nexport B = "two"\nC=\'x=y\'\nbad line\n')
    assert env == {"A": "1", "B": "two", "C": "x=y"}


def _hit(primary, *featured):
    mk = lambda i, n: {"id": i, "name": n, "image_url": f"https://img/{i}.png", "header_image_url": None,
                       "url": f"https://genius.com/artists/{i}"}
    return {"result": {"primary_artist": mk(*primary), "featured_artists": [mk(*f) for f in featured]}}


def test_pick_genius_artist_skips_other_artists():
    hits = [_hit((45, "Eminem"), (1, "Juice WRLD")), _hit((1, "Juice WRLD"))]
    a = pick_genius_artist(hits, "juice wrld")
    assert a["genius_id"] == 1 and a["name"] == "Juice WRLD"
    assert pick_genius_artist([_hit((45, "Eminem"))], "Juice WRLD") is None
    assert pick_genius_artist(hits, "") is None


def test_is_placeholder():
    assert is_placeholder("https://assets.genius.com/images/default_avatar_300.png")
    assert is_placeholder(None)
    assert not is_placeholder("https://images.genius.com/abc.921x921x1.png")
