"""Adding calendars: a new one on the phone, one by its link, an online account, Google.

A password or Google's key goes into the phone's keyring, by way of Evolution Data Server, which is what uses them.
Neither is ever written anywhere else or logged.
"""
import secrets
import urllib.parse

from gi.repository import Gio, GLib

from .events import EDataServer, Wrong

E = EDataServer
KNOWN = {      # where the servers people name by their provider are
    "icloud": "https://caldav.icloud.com/",
    "fastmail": "https://caldav.fastmail.com/",
}


def _address(text, schemes=("https", "http")):
    text = text.strip()
    if text.startswith(("webcal://", "webcals://")):
        text = "https://" + text.split("://", 1)[1]
    if "://" not in text:
        text = "https://" + text
    parts = urllib.parse.urlsplit(text)
    if parts.scheme not in schemes or not parts.hostname or " " in text:
        raise Wrong("That isn't a web address")
    return parts, text


EVENTS = E.WebDAVDiscoverSupports.EVENTS
# Evolution Data Server would ask for mail, contacts and tasks too.
GOOGLE_SCOPE = "https://www.googleapis.com/auth/calendar"


class Accounts:
    def __init__(self, registry):
        self.registry = registry
        self.google = None          # the sign-in that is waiting for the browser

    def local(self, name):
        source = E.Source.new(None, None)
        source.set_display_name(name.strip() or "Calendar")
        source.set_parent("local-stub")
        source.get_extension(E.SOURCE_EXTENSION_CALENDAR).set_backend_name("local")
        self.registry.commit_source_sync(source, None)
        return source.get_uid()

    def link(self, address, name):
        """A calendar somebody publishes. Only read."""
        parts, text = _address(address)
        source = E.Source.new(None, None)
        source.set_display_name(name.strip() or parts.hostname)
        source.set_parent("webcal-stub")
        source.get_extension(E.SOURCE_EXTENSION_CALENDAR).set_backend_name("webcal")
        source.get_extension(E.SOURCE_EXTENSION_WEBDAV_BACKEND).set_uri(GLib.Uri.parse(text, GLib.UriFlags.ENCODED))
        source.get_extension(E.SOURCE_EXTENSION_SECURITY).set_secure(parts.scheme == "https")
        source.get_extension(E.SOURCE_EXTENSION_OFFLINE).set_stay_synchronized(True)
        self._refreshes(source)
        self.registry.commit_source_sync(source, None)
        return source.get_uid()

    def caldav(self, server, user, password):
        """An account on a CalDAV server. Its calendars are looked up there, and turn up by themselves."""
        parts, text = _address(KNOWN.get(server.strip().lower(), server))
        user = user.strip()
        if not user or not password:
            raise Wrong("It needs a name and a password")
        try_out(text, user, password)
        source = self._collection("webdav", user, parts.hostname)
        source.get_extension(E.SOURCE_EXTENSION_COLLECTION).set_calendar_url(text)
        login = source.get_extension(E.SOURCE_EXTENSION_AUTHENTICATION)
        login.set_host(parts.hostname)
        login.set_user(user)
        login.set_method("plain/password")
        self.registry.commit_source_sync(source, None)
        source = self.registry.ref_source(source.get_uid())
        given = E.NamedParameters.new()
        given.set(E.SOURCE_CREDENTIAL_USERNAME, user)
        given.set(E.SOURCE_CREDENTIAL_PASSWORD, password)
        source.store_password_sync(password, True, None)
        source.invoke_authenticate_sync(given, None)
        self.registry.refresh_backend_sync(source.get_uid(), None)
        return source.get_uid()

    def _collection(self, backend, identity, name):
        source = E.Source.new(None, None)
        source.set_display_name(name if backend != "google" else identity)
        collection = source.get_extension(E.SOURCE_EXTENSION_COLLECTION)
        collection.set_backend_name(backend)
        collection.set_identity(identity)
        collection.set_calendar_enabled(True)
        collection.set_contacts_enabled(False)
        collection.set_mail_enabled(False)
        return source

    def _refreshes(self, source):
        refresh = source.get_extension(E.SOURCE_EXTENSION_REFRESH)
        refresh.set_enabled(True)
        refresh.set_interval_minutes(60)

    # ── Google: signed in to in the browser, which hands back a code ────────
    def google_start(self, user):
        """The page to open. Google sends the browser from there to an address that comes back as google_end."""
        user = user.strip()
        if "@" not in user:
            raise Wrong("It needs your Google address")
        source = self._collection("google", user, user)
        login = source.get_extension(E.SOURCE_EXTENSION_AUTHENTICATION)
        login.set_host("www.googleapis.com")
        login.set_user(user)
        login.set_method("Google")
        service = E.OAuth2Services.new().find(source)
        if service is None:
            raise Wrong("This phone's calendar service can't sign in to Google")
        # Only the answer to this page is taken, not one that some other page sends.
        state = secrets.token_urlsafe(16)
        self.google = (service, source, state)
        return service.get_authentication_uri(source) + "?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": service.get_client_id(source), "redirect_uri": service.get_redirect_uri(source),
            "login_hint": user, "include_granted_scopes": "false", "state": state, "scope": GOOGLE_SCOPE})

    def google_end(self, address):
        if self.google is None:
            raise Wrong("Nobody is signing in just now")
        service, source, state = self.google
        given = urllib.parse.parse_qs(urllib.parse.urlsplit(address).query)
        if given.get("state") != [state]:
            raise Wrong("That isn't the sign-in this phone started")
        if "code" not in given:
            self.google = None
            raise Wrong("Google didn't let Calendar in")
        service.receive_and_store_token_sync(source, given["code"][0], lambda *_: self.registry.ref_builtin_proxy(), None, None)
        self.google = None
        self.registry.commit_source_sync(source, None)
        source = self.registry.ref_source(source.get_uid())
        source.invoke_authenticate_sync(None, None)
        self.registry.refresh_backend_sync(source.get_uid(), None)
        return source.get_uid()

    def remove(self, uid):
        source = self.registry.ref_source(uid)
        if source is None or not source.get_removable():
            raise Wrong("That one belongs to the phone")
        try:
            source.delete_password_sync(None)
        except GLib.Error:
            pass
        source.remove_sync(None)


def try_out(address, user, password):
    """Says now, not some time later, that a password is wrong or that a server isn't there or has no calendars."""
    source = E.Source.new(None, None)
    login = source.get_extension(E.SOURCE_EXTENSION_AUTHENTICATION)
    login.set_host(urllib.parse.urlsplit(address).hostname)
    login.set_user(user)
    source.get_extension(E.SOURCE_EXTENSION_WEBDAV_BACKEND).set_uri(GLib.Uri.parse(address, GLib.UriFlags.ENCODED))
    given = E.NamedParameters.new()
    given.set(E.SOURCE_CREDENTIAL_USERNAME, user)
    given.set(E.SOURCE_CREDENTIAL_PASSWORD, password)
    try:
        found = E.webdav_discover_sources_sync(source, address, EVENTS, given, None)
    except GLib.Error as e:
        if "nauthori" in e.message or "401" in e.message:
            raise Wrong("That name or password isn't right") from e
        raise Wrong(f"The server didn't answer as a calendar: {e.message}") from e
    if not found[3]:
        raise Wrong("There are no calendars in that account")
