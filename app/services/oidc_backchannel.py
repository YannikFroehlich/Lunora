"""OpenID Connect Back-Channel Logout 1.0: verify the logout token Keycloak POSTs to us.

Keycloak sends `logout_token` (a JWT signed with the realm key, RS256) when a user signs out
anywhere, e.g. on the portal. Unlike the ID token at sign-in, this request comes from the outside
to a public endpoint, so the signature IS checked, against the realm's JWKS. `verify_signed_token`
does that check for any realm JWT; the MCP endpoint's access tokens use it too (assistant_access.py).
Stdlib + `cryptography`; tests in app/tests/test_sso.py and app/tests/test_assistant_access.py.
"""

import base64
import json
import time
from urllib import request as urlrequest

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

BACKCHANNEL_EVENT = "http://schemas.openid.net/event/backchannel-logout"
MAX_AGE = 300  # seconds a logout token is accepted after it was issued (plus the same clock skew)
JWKS_TTL = 3600
REFETCH_COOLDOWN = 60  # at most one JWKS request per minute for unknown key ids

_jwks_cache = {}  # issuer -> (fetched_at, {kid: public key})


class TokenError(Exception):
    pass


class LogoutTokenError(TokenError):
    pass


def _b64(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _int(value):
    return int.from_bytes(_b64(value), "big")


def _fetch_keys(issuer, user_agent):
    # Cloudflare in front of Keycloak rejects urllib's default User-Agent (error 1010).
    req = urlrequest.Request(f"{issuer}/protocol/openid-connect/certs", headers={"User-Agent": user_agent})
    with urlrequest.urlopen(req, timeout=10) as response:
        jwks = json.loads(response.read().decode("utf-8"))
    return {
        k["kid"]: rsa.RSAPublicNumbers(_int(k["e"]), _int(k["n"])).public_key()
        for k in jwks.get("keys", [])
        if k.get("kty") == "RSA" and k.get("use", "sig") == "sig" and "kid" in k
    }


def _key(issuer, kid, user_agent):
    fetched_at, keys = _jwks_cache.get(issuer, (0, {}))
    age = time.time() - fetched_at
    # Unknown kid: Keycloak may have rotated keys. The cooldown keeps forged tokens with random
    # kids from making us call Keycloak on every request.
    if age > JWKS_TTL or (kid not in keys and age > REFETCH_COOLDOWN):
        try:
            keys = _fetch_keys(issuer, user_agent)
        except (OSError, ValueError, KeyError) as error:
            raise TokenError("JWKS not available") from error
        _jwks_cache[issuer] = (time.time(), keys)
    if kid not in keys:
        raise TokenError("unknown signing key")
    return keys[kid]


def verify_signed_token(token, *, issuer, user_agent):
    """The claims of a JWT whose RS256 signature matches a key of the realm's JWKS, else TokenError.

    Only the signature: every caller checks the claims that matter for its kind of token.
    """
    try:
        header_b64, payload_b64, signature_b64 = token.split(".")
        header = json.loads(_b64(header_b64))
        claims = json.loads(_b64(payload_b64))
        signature = _b64(signature_b64)
    except (AttributeError, ValueError) as error:
        raise TokenError("malformed token") from error
    if (
        not isinstance(header, dict)
        or not isinstance(claims, dict)
        or header.get("alg") != "RS256"
        or not isinstance(header.get("kid"), str)
    ):
        raise TokenError("unsupported token")
    try:
        _key(issuer, header.get("kid"), user_agent).verify(
            signature, f"{header_b64}.{payload_b64}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
        )
    except InvalidSignature as error:
        raise TokenError("bad signature") from error
    return claims


def verify_logout_token(token, *, issuer, client_id, user_agent, now=None):
    """Return the claims of a valid logout token (they contain `sid` and/or `sub`), else raise."""
    try:
        claims = verify_signed_token(token, issuer=issuer, user_agent=user_agent)
    except TokenError as error:
        raise LogoutTokenError(str(error)) from error

    now = time.time() if now is None else now
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    issued_at, expires_at = claims.get("iat"), claims.get("exp")
    events = claims.get("events")
    if (
        claims.get("iss") != issuer
        or client_id not in audiences
        or not isinstance(issued_at, (int, float))
        or abs(now - issued_at) > MAX_AGE
        or (isinstance(expires_at, (int, float)) and expires_at < now - MAX_AGE)
        or not isinstance(events, dict)
        or BACKCHANNEL_EVENT not in events
        or "nonce" in claims  # an ID token must never pass as a logout token
        or not (claims.get("sid") or claims.get("sub"))
    ):
        raise LogoutTokenError("invalid claims")
    return claims
