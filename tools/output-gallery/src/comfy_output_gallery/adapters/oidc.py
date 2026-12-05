from dataclasses import dataclass
from typing import Literal, Protocol

import jwt
from pydantic import BaseModel, Field, ValidationError

from ..domain import Subject


class InvalidAccessToken(Exception):
    """The request did not establish an authenticated Keycloak subject."""


class GalleryAccessDenied(Exception):
    """The authenticated principal lacks the gallery client role."""


class IdentityUnavailable(Exception):
    """The identity provider could not be consulted."""


class KeyResolver(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK: ...


class ClientAccess(BaseModel):
    roles: list[str]


class KeycloakAccessClaims(BaseModel):
    sub: Subject
    typ: Literal["Bearer"]
    resource_access: dict[str, ClientAccess] = Field(default_factory=dict)


@dataclass(frozen=True)
class KeycloakIdentity:
    issuer: str
    audience: str
    role: str
    keys: KeyResolver

    def authenticate(self, token: str) -> str:
        try:
            if len(token) > 8192 or jwt.get_unverified_header(token)["alg"] != "RS256":
                raise InvalidAccessToken
            key = self.keys.get_signing_key_from_jwt(token)
            claims = KeycloakAccessClaims.model_validate(
                jwt.decode(
                    token,
                    key,
                    algorithms=["RS256"],
                    audience=self.audience,
                    issuer=self.issuer,
                    leeway=10,
                    options={"require": ["exp", "iat", "sub", "typ", "iss", "aud"]},
                )
            )
        except jwt.PyJWKClientConnectionError as error:
            raise IdentityUnavailable from error
        except (jwt.PyJWTError, KeyError, ValidationError) as error:
            raise InvalidAccessToken from error
        client = claims.resource_access.get(self.audience)
        if client is None or self.role not in client.roles:
            raise GalleryAccessDenied
        return claims.sub
