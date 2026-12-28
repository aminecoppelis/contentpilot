"""Product limits shared by strategy prompts and output validation."""
import re


STRATEGY_FORMAT_RULES = """
FORMATS RÉELLEMENT DISPONIBLES DANS L'APPLICATION
- Une action produit un seul post : texte, texte avec une seule image, ou texte avec une seule vidéo.
- Aucun carrousel/carousel, album multi-images, document PDF, diaporama ou suite de slides : l'application ne sait pas les générer et les publier.
- Remplace une idée de carrousel par un post synthétique avec un visuel unique (par exemple une infographie), en conservant le sujet, l'angle et le CTA.
- Pour une série éditoriale, crée des actions séparées, chacune avec son propre post et sa date.
- Applique ces limites aux titres, descriptions, formats, livrables, piliers, blueprints et consignes media_prefill, même si le contexte ou une ancienne stratégie propose un format indisponible.
"""

_UNSUPPORTED = re.compile(
    r"\b(?:car+ousels?|car+ouss?els?|carrusel(?:es)?|carosell[oi]|karussell\w*|"
    r"slides?|slideshow|diaporamas?|multi[-_ ]?images?)\b|"
    r"карусел\w*|شرائح",
    re.IGNORECASE,
)


def unsupported_strategy_format(value):
    """Return the offending format in generated specifications, including media."""
    if isinstance(value, dict):
        for key, child in value.items():
            # Evidence may quote past posts or the user's business verbatim.
            if key in {'evidence', 'observed_facts', 'do_not_do', 'current_text'}:
                continue
            found = unsupported_strategy_format(child)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = unsupported_strategy_format(child)
            if found:
                return found
    elif isinstance(value, str):
        match = _UNSUPPORTED.search(value)
        if match:
            return match.group()
    return None
