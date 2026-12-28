import pytest

from app.services.ai_contracts import _finalize_ready_post_text
from app.services.copy_ready import build_copy_ready_text
from app.services.publishing import final_post_text, outcome_error


@pytest.mark.parametrize("styled", ["𝐓𝐞𝐬𝐭", "𝑇𝑒𝑠𝑡", "T̲e̲s̲t̲"])
def test_styled_legacy_post_survives_reopening_and_publication(styled):
    text = f"{styled} utile\n\nUne idée.\n\n{styled} maintenant"
    idea = {"title": "Test utile", "call_to_action": "Test maintenant"}
    for _ in range(2):
        assert build_copy_ready_text(idea, text) == text
    assert final_post_text(idea, version_text=text, cta="", hashtags=[]) == text


def test_dense_body_stays_readable_when_published():
    body = " ".join(f"Exemple {n} avec une explication concrète et une piste à essayer." for n in range(9))
    text = _finalize_ready_post_text(body, "Contactez-nous.", ["#test"], "")
    result = final_post_text({}, version_text=text, cta="Contactez-nous.", hashtags=["#test"])
    assert max(map(len, result.split("\n\n"))) <= 220
    assert " ".join(result.split()) == body + " Contactez-nous. #test"


def test_publication_error_explains_denial_without_token():
    message = outcome_error({"status_code": 403, "body": {"error": {"message": "access_token=secret"}}})
    assert "autorisations" in message and "secret" not in message
