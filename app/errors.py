"""User-facing errors: explain observed failures without exposing request data."""
from __future__ import annotations

import json
import logging
import re
from uuid import uuid4

import httpx

logger = logging.getLogger('app.errors')


def safe_message(value: object, limit: int = 700) -> str:
    text = str(value or '')
    # URLs may carry OAuth codes, API keys, signatures or session identifiers.
    text = re.sub(r'https?://[^\s<>"\']+', '[adresse masquée]', text)
    text = re.sub(r'(?i)bearer\s+\S+', 'Bearer [masqué]', text)
    text = re.sub(
        r'''(?ix)(["']?(?:access_token|refresh_token|client_secret|api_key|password|authorization|request_token|session_id)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;}]+)''',
        r'\1[masqué]', text,
    )
    text = re.sub(r'\bsk-[A-Za-z0-9_-]+', '[clé masquée]', text)
    return ' '.join(text.split())[:limit]


def http_message(status: int) -> str:
    return {
        400: 'La demande est invalide. Vérifiez les informations saisies.',
        401: 'Votre session a expiré ou vous êtes déconnecté. Reconnectez-vous puis reprenez cette action.',
        403: 'Vous ne disposez pas des droits nécessaires dans cette entreprise. Contactez son administrateur.',
        404: 'Cet élément est introuvable ou inaccessible dans l’entreprise sélectionnée. Actualisez la page et vérifiez votre entreprise.',
        405: 'Cette action n’est pas disponible à cette adresse. Actualisez la page.',
        409: 'Cet élément a changé depuis son ouverture. Actualisez la page avant de réessayer.',
        413: 'Le fichier envoyé dépasse la taille autorisée. Réduisez sa taille puis réessayez.',
        415: 'Ce format de fichier n’est pas accepté. Choisissez un format indiqué dans le formulaire.',
        422: 'Certaines informations sont manquantes ou invalides. Vérifiez les champs signalés.',
        429: 'Trop de demandes ont été envoyées. Patientez avant de réessayer.',
        500: 'Le serveur n’a pas pu terminer cette action. La cause doit être vérifiée dans les journaux du serveur.',
        502: 'Un service externe a renvoyé une réponse inutilisable. Réessayez dans quelques instants.',
        503: 'Le service est temporairement indisponible. Réessayez dans quelques instants.',
        504: 'Le serveur n’a pas reçu de réponse à temps. Vérifiez l’état de l’action avant de la relancer.',
    }.get(status, f'La demande a échoué (HTTP {status}). Actualisez la page avant de réessayer.')


def provider_message(provider: str, status: int, body: object = None) -> str:
    """Use only error fields, never echo a complete provider response."""
    reason = {
        400: 'La demande a été refusée. Vérifiez les paramètres du contenu ou de la connexion.',
        401: 'L’authentification a été refusée. Reconnectez le compte ou vérifiez la clé API configurée.',
        402: 'Le service exige un paiement ou des crédits supplémentaires. Vérifiez le solde et l’abonnement.',
        403: 'L’accès a été refusé. Vérifiez les autorisations du compte et de l’application connectée.',
        404: 'La ressource demandée est introuvable. Vérifiez le compte, le média ou le modèle sélectionné.',
        408: 'Le délai de traitement a été dépassé. Vérifiez l’état de l’action avant de la relancer.',
        413: 'Le contenu envoyé est trop volumineux. Réduisez sa taille.',
        422: 'Les paramètres ont été refusés. Vérifiez le format et les champs du contenu.',
        429: 'La limite de requêtes est atteinte. Patientez avant de réessayer.',
    }.get(status)
    if not reason:
        reason = ('Le service rencontre une erreur serveur. Réessayez plus tard.' if status >= 500
                  else 'Le service a refusé l’opération. Consultez le détail ci-dessous.')
    detail = ''
    if isinstance(body, dict):
        error = body.get('error') or body.get('errors') or body
        if isinstance(error, list):
            error = error[0] if error else {}
        if isinstance(error, dict):
            detail = safe_message(error.get('error_user_msg') or error.get('message') or error.get('error_description'))
        elif isinstance(error, str):
            detail = safe_message(body.get('error_description') or error)
    code = f' (HTTP {status})' if status >= 400 else ''
    return f'{provider}{code} : {reason}' + (f' Détail du service : {detail}' if detail else '')


def exception_message(exc: Exception, operation: str = 'Cette action', provider: str | None = None, *, validation: bool = True) -> str:
    """Keep useful application validation messages; never expose arbitrary exceptions."""
    if not provider and isinstance(exc, httpx.RequestError):
        try:
            host = exc.request.url.host
            provider = {'openrouter.ai': 'OpenRouter', 'graph.facebook.com': 'Facebook / Meta',
                        'graph.instagram.com': 'Instagram', 'api.instagram.com': 'Instagram',
                        'api.buffer.com': 'Buffer', 'pixabay.com': 'Pixabay',
                        'www.googleapis.com': 'YouTube / Google', 'oauth2.googleapis.com': 'Google'}.get(host)
        except RuntimeError:
            pass
    target = provider or 'le serveur'
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            body = exc.response.json()
        except ValueError:
            body = None
        return f'{operation} — ' + provider_message(provider or 'Service externe', exc.response.status_code, body)
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return f'{operation} : {target} n’a pas répondu dans le délai prévu. Vérifiez l’état de l’action avant de la relancer.'
    if isinstance(exc, (httpx.TransportError, ConnectionError)):
        return f'{operation} : la connexion avec {target} a échoué. Vérifiez la connexion réseau et réessayez.'
    if isinstance(exc, json.JSONDecodeError):
        return f'{operation} : {target} a renvoyé une réponse illisible au lieu des données attendues. Réessayez plus tard.'
    if isinstance(exc, ValueError) and str(exc).strip() and validation:
        return f'{operation} : {safe_message(exc)}'
    if isinstance(exc, FileNotFoundError):
        return f'{operation} : le fichier nécessaire est introuvable. Importez-le à nouveau.'
    reference = getattr(exc, '_user_error_reference', None) or uuid4().hex[:12]
    exc._user_error_reference = reference
    logger.error('%s failed [%s]', operation, reference, exc_info=(type(exc), exc, exc.__traceback__))
    return f'{operation} : une erreur interne empêche le traitement. Contactez l’administrateur avec la référence {reference}.'


_FIELDS = {
    'idea_id': 'Publication', 'strategy_id': 'Stratégie', 'action_id': 'Action',
    'account_id': 'Compte social', 'media_id': 'Média', 'file': 'Fichier',
    'email': 'Adresse e-mail', 'password': 'Mot de passe', 'q': 'Recherche',
    'planned_for': 'Date prévue', 'scheduled_at': 'Date de publication',
    'start': 'Date de début', 'end': 'Date de fin', 'page': 'Page',
}


def validation_fields(errors: list[dict]) -> list[dict]:
    fields = []
    for error in errors:
        loc = [str(x) for x in error.get('loc', ()) if x not in ('body', 'query', 'path', 'header')]
        name = '.'.join(loc) or 'requête'
        label = _FIELDS.get(loc[-1] if loc else '', name)
        kind = str(error.get('type') or '')
        reason = 'valeur invalide'
        if kind == 'missing':
            reason = 'champ obligatoire'
        elif kind == 'json_invalid':
            reason = 'données envoyées illisibles ; actualisez la page puis réessayez'
        elif kind.endswith('_parsing') or kind.endswith('_type'):
            reason = 'format incorrect'
        elif kind in ('greater_than', 'greater_than_equal', 'less_than', 'less_than_equal'):
            ctx = error.get('ctx') or {}
            bound = next((ctx[k] for k in ('gt', 'ge', 'lt', 'le') if k in ctx), None)
            direction = {'greater_than': 'strictement supérieure à', 'greater_than_equal': 'supérieure ou égale à',
                         'less_than': 'strictement inférieure à', 'less_than_equal': 'inférieure ou égale à'}[kind]
            reason = f'la valeur doit être {direction} {bound}'
        elif kind in ('string_too_short', 'string_too_long'):
            ctx = error.get('ctx') or {}
            reason = (f"au moins {ctx.get('min_length')} caractères" if kind == 'string_too_short'
                      else f"au maximum {ctx.get('max_length')} caractères")
        fields.append({'field': name, 'message': f'{label} : {reason}.'})
    return fields
