from fastapi.testclient import TestClient

from app.main import app
from app.validation import validate_meeting


def _meeting_with_votes(director_votes: dict[str, str]) -> dict:
    return {
        "board_term": "term-1",
        "meeting_number": "meeting-1",
        "mode": "onsite",
        "venue": "room-a",
        "attendance": [
            {"person_id": 11, "status": "onsite"},
            {"person_id": 12, "status": "remote"},
        ],
        "proposals": [
            {
                "title": "proposal-a",
                "body_json": {"type": "doc"},
                "vote": {"agree": 1, "oppose": 0, "abstain": 0, "recuse": 1},
                "director_votes": director_votes,
                "recused_person_ids": [12],
            }
        ],
    }


def test_per_director_votes_match_aggregate_and_recusal():
    result = validate_meeting(_meeting_with_votes({"11": "agree", "12": "recuse"}))
    assert result["valid"] is True


def test_per_director_votes_reject_missing_participant():
    result = validate_meeting(_meeting_with_votes({"11": "agree"}))
    assert result["valid"] is False


def test_mother_proposal_skips_vote_and_validates_children():
    meeting = _meeting_with_votes({})
    mother = meeting["proposals"][0]
    mother["vote"] = {"agree": 0, "oppose": 0, "abstain": 0, "recuse": 0}
    mother["recused_person_ids"] = []
    mother["children"] = [
        {
            "title": "child-a",
            "vote": {"agree": 1, "oppose": 0, "abstain": 0, "recuse": 1},
            "director_votes": {"11": "agree", "12": "recuse"},
            "recused_person_ids": [12],
        }
    ]

    result = validate_meeting(meeting)
    assert result["valid"] is True


def test_output_directory_can_be_changed(tmp_path):
    with TestClient(app) as client:
        token = client.get("/api/session").json()["token"]
        headers = {"X-Session-Token": token}
        target = tmp_path / "custom-output"

        response = client.put(
            "/api/settings/output-directory",
            headers=headers,
            json={"path": str(target)},
        )

        assert response.status_code == 200
        assert response.json()["path"] == str(target.resolve())
        assert target.is_dir()
        assert client.get("/api/settings/output-directory").json()["path"] == str(target.resolve())
