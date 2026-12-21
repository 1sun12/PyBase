"""Hook events and the app's hook registry (``core/events.go``, ``core/app.go``).

Record hooks are tagged with the collection name and id, so a handler bound with
``app.on_record_create("posts")`` only runs for that collection.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pybase.tools.hook import Event, Handler, Hook, TaggedHook

__all__ = [
    "AppEvent",
    "BatchRequestEvent",
    "FileDownloadRequestEvent",
    "FileTokenRequestEvent",
    "HookBinder",
    "MailerEvent",
    "MailerRecordEvent",
    "RecordEmailChangeRequestEvent",
    "Hooks",
    "RecordAuthRequestEvent",
    "RecordAuthWithPasswordRequestEvent",
    "RecordEnrichEvent",
    "RecordErrorEvent",
    "RecordEvent",
    "RecordOAuth2RequestEvent",
    "RecordOTPRequestEvent",
    "RecordRequestEvent",
    "RecordsListRequestEvent",
]


class AppEvent(Event):
    """``on_bootstrap`` / ``on_serve``. ``router`` is set for serve: add custom routes there."""

    def __init__(self, app: Any, router: Any = None) -> None:
        self.app, self.router = app, router

    def tags(self) -> list[str]:
        return []


class RecordEvent(Event):
    def __init__(self, app: Any, record: Any, type: str) -> None:
        self.app, self.record, self.type = app, record, type

    def tags(self) -> list[str]:
        return self.record.hook_tags()


class RecordErrorEvent(RecordEvent):
    def __init__(self, app: Any, record: Any, type: str, error: BaseException) -> None:
        super().__init__(app, record, type)
        self.error = error


class RecordEnrichEvent(Event):
    def __init__(self, app: Any, record: Any, request_info: Any) -> None:
        self.app, self.record, self.request_info = app, record, request_info

    def tags(self) -> list[str]:
        return self.record.hook_tags()


class _CollectionEvent(Event):
    response: Any  # set by the handler; annotation only, so reads still fall through to the HTTP event
    collection: dict[str, Any]

    def tags(self) -> list[str]:
        return [t for t in (self.collection["id"], self.collection["name"]) if t]


class RecordRequestEvent(_CollectionEvent):
    """A record API request. ``e.request``/``e.auth`` come from the HTTP request event."""

    def __init__(self, request_event: Any, collection: dict[str, Any], record: Any) -> None:
        self.request_event, self.collection, self.record = request_event, collection, record
        self.app = request_event.app

    def __getattr__(self, name: str) -> Any:
        return getattr(self.request_event, name)


class RecordAuthRequestEvent(RecordRequestEvent):
    """``record_auth_request``: fires before any auth response; ``e.token`` can be replaced."""

    def __init__(self, request_event: Any, collection: dict[str, Any], record: Any, token: str, auth_method: str) -> None:
        super().__init__(request_event, collection, record)
        self.token, self.auth_method = token, auth_method


class RecordAuthWithPasswordRequestEvent(RecordRequestEvent):
    """``record_auth_with_password_request``: ``e.record`` is None when no identity matched."""

    def __init__(
        self, request_event: Any, collection: dict[str, Any], record: Any, identity: str, identity_field: str, password: str
    ) -> None:
        super().__init__(request_event, collection, record)
        self.identity, self.identity_field, self.password = identity, identity_field, password


class RecordEmailChangeRequestEvent(RecordRequestEvent):
    """``record_request_email_change_request`` and ``record_confirm_email_change_request``."""

    def __init__(self, request_event: Any, collection: dict[str, Any], record: Any, new_email: str) -> None:
        super().__init__(request_event, collection, record)
        self.new_email = new_email


class RecordOTPRequestEvent(RecordRequestEvent):
    """``record_request_otp_request`` (``e.password`` is the new code) and ``record_auth_with_otp_request`` (``e.otp``)."""

    def __init__(self, request_event: Any, collection: dict[str, Any], record: Any, password: str = "", otp: Any = None) -> None:
        super().__init__(request_event, collection, record)
        self.password, self.otp = password, otp


class RecordOAuth2RequestEvent(RecordRequestEvent):
    """``record_auth_with_oauth2_request``: ``e.record`` is None for a new user. Set it to pick the account yourself."""

    def __init__(self, request_event: Any, collection: dict[str, Any], record: Any, provider_name: str, user: Any, create_data: dict[str, Any]) -> None:
        super().__init__(request_event, collection, record)
        self.provider_name, self.user, self.create_data, self.is_new = provider_name, user, create_data, record is None


class MailerEvent(AppEvent):
    """``mailer_send``: every email, just before it's sent. Change ``e.message``, or skip ``e.next()`` to send it yourself."""

    def __init__(self, app: Any, message: Any) -> None:
        super().__init__(app)
        self.message = message


class MailerRecordEvent(MailerEvent):
    """``mailer_record_*_send``: an email to an auth record. ``e.meta`` holds its token or other details."""

    def __init__(self, app: Any, record: Any, message: Any, meta: dict[str, Any]) -> None:
        super().__init__(app, message)
        self.record, self.meta = record, meta

    def tags(self) -> list[str]:
        return self.record.hook_tags()


class FileTokenRequestEvent(RecordRequestEvent):
    """``file_token_request``: ``e.token`` can be replaced."""

    def __init__(self, request_event: Any, record: Any, token: str) -> None:
        super().__init__(request_event, record.collection, record)
        self.token = token


class FileDownloadRequestEvent(RecordRequestEvent):
    """``file_download_request``: ``e.served_path`` is the storage key, ``e.served_name`` the name sent to the client."""

    def __init__(self, request_event: Any, collection: dict[str, Any], record: Any, field: dict[str, Any], path: str, name: str) -> None:
        super().__init__(request_event, collection, record)
        self.field, self.served_path, self.served_name = field, path, name


class BatchRequestEvent(AppEvent):
    """``batch_request``: ``e.batch`` is the list of ``{method, url, headers, body}`` requests."""

    response: Any

    def __init__(self, request_event: Any, batch: list[dict[str, Any]]) -> None:
        super().__init__(request_event.app)
        self.request_event, self.batch = request_event, batch


class RecordsListRequestEvent(_CollectionEvent):
    def __init__(self, request_event: Any, collection: dict[str, Any], records: list[Any], result: dict[str, Any]) -> None:
        self.request_event, self.collection, self.records, self.result = request_event, collection, records, result
        self.app = request_event.app

    def __getattr__(self, name: str) -> Any:
        return getattr(self.request_event, name)


RECORD_HOOKS = (
    "record_validate",
    "record_create",
    "record_create_execute",
    "record_after_create_success",
    "record_after_create_error",
    "record_update",
    "record_update_execute",
    "record_after_update_success",
    "record_after_update_error",
    "record_delete",
    "record_delete_execute",
    "record_after_delete_success",
    "record_after_delete_error",
    "record_enrich",
    "records_list_request",
    "record_view_request",
    "record_create_request",
    "record_update_request",
    "record_delete_request",
    "record_auth_request",
    "record_auth_with_password_request",
    "record_auth_refresh_request",
    "record_request_password_reset_request",
    "record_confirm_password_reset_request",
    "record_request_verification_request",
    "record_confirm_verification_request",
    "record_request_email_change_request",
    "record_confirm_email_change_request",
    "mailer_record_auth_alert_send",
    "mailer_record_password_reset_send",
    "mailer_record_verification_send",
    "mailer_record_email_change_send",
    "mailer_record_otp_send",
    "record_request_otp_request",
    "record_auth_with_otp_request",
    "record_auth_with_oauth2_request",
    "file_token_request",
    "file_download_request",
)
APP_HOOKS = (*RECORD_HOOKS, "bootstrap", "serve", "batch_request", "mailer_send")


class Hooks:
    """One ``Hook`` per event name, e.g. ``hooks.record_create``."""

    def __init__(self) -> None:
        for name in APP_HOOKS:
            setattr(self, name, Hook())

    def __getitem__(self, name: str) -> Hook[Any]:
        return getattr(self, name)

    if TYPE_CHECKING:  # the hooks are set in __init__ from APP_HOOKS

        def __getattr__(self, name: str) -> Hook[Any]: ...


class HookBinder:
    """What ``app.on_record_create("posts")`` returns: a decorator that is also a ``TaggedHook``."""

    def __init__(self, hook: Hook[Any], tags: tuple[str, ...], priority: int = 0) -> None:
        self.tagged = TaggedHook(hook, *tags)
        self.priority = priority

    def __call__(self, func: Callable[[Any], Any]) -> Callable[[Any], Any]:
        self.tagged.bind(Handler(func, priority=self.priority))
        return func

    def bind(self, handler: Handler[Any]) -> str:
        return self.tagged.bind(handler)

    def bind_func(self, func: Callable[[Any], Any]) -> str:
        return self.tagged.bind(Handler(func, priority=self.priority))

    def unbind(self, *ids: str) -> None:
        self.tagged.unbind(*ids)
