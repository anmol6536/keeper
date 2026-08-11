-- Track whether the client actually supplied redirect_uri explicitly at /authorize,
-- so /token can correctly enforce (or not enforce) requiring it during code exchange
-- per the OAuth 2.1 spec, instead of the provider always claiming it was explicit.
ALTER TABLE oauth_authorization_codes
    ADD COLUMN redirect_uri_provided_explicitly BOOLEAN NOT NULL DEFAULT TRUE;
