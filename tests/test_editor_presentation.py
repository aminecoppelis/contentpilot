import unittest
from tests.render_editor_fixtures import render
from app.i18n import SUPPORTED_LOCALES


class EditorPresentationTests(unittest.TestCase):
    def test_only_the_post_with_a_selected_visual_opens_in_review(self):
        html = render('fr', selected_index=1)
        self.assertRegex(html, r'<article[^>]+id="card-0"[^>]+data-flow-step="0"')
        self.assertRegex(html, r'<article[^>]+id="card-1"[^>]+data-flow-step="2"')

    def test_published_content_does_not_offer_publication_in_any_language(self):
        for locale in SUPPORTED_LOCALES:
            html = render(locale, published=True)
            self.assertNotIn('id="publish-btn-', html)
            self.assertNotIn('id="validation-actions-', html)
            self.assertIn('data-flow-step="2"', html)

    def test_preview_contains_no_simulated_engagement(self):
        for locale in SUPPORTED_LOCALES:
            for platform in ['linkedin', 'facebook', 'instagram']:
                html = render(locale, platform)
                self.assertNotIn('class="lpStats"', html)
                self.assertNotIn('class="lpLikes"', html)
                self.assertNotIn('js.editor.', html)
                self.assertIn('postPreviewNotice', html)
                self.assertIn('id="copy-0"', html)
                self.assertIn('id="publish-btn-0"', html)

    def test_read_only_has_no_publish_actions_or_broken_status_description(self):
        html = render('fr', read_only=True)
        self.assertNotIn('id="publish-btn-', html)
        self.assertNotIn('aria-describedby="post-edit-status-', html)
        self.assertIn('readonly aria-readonly="true"', html)
