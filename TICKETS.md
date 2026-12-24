# Ticket tracker

Who works on what, until every contributor has their own GitHub account here. This file lives only on the `tracker` branch. How to claim, update and release a ticket is in [`AGENTS.md`](https://github.com/1sun12/PyBase/blob/main/AGENTS.md#temporary-claim-a-ticket-in-the-tracker).

- **Who** is a nickname. This page is public, so don't use real names or email addresses.
- **State** is `open`, `claimed`, `in review` or `done`.
- **Milestone** is the version a ticket belongs to: first 0.2.8, then 0.2.9, then 0.3.0. 0.3.0 is released once everything the attack suite found is fixed.
- **Waits for** lists what must be merged or approved first. Don't start a ticket before that, also if it has your name.
- **Shares files with** lists tickets that change the same files. Talk to whoever has them before you start.

| Issue | Ticket | Milestone | Branch | Who | State | Waits for | Shares files with |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [#2](https://github.com/1sun12/PyBase/issues/2) | A field pattern can take exponential time | 0.2.8 | `fix/0020-pattern-engine` | CodeDemon | done |  | #8, #24 |
| [#3](https://github.com/1sun12/PyBase/issues/3) | Password guessing spread over many addresses isn't limited | 0.2.8 | `fix/0021-per-account-login-limit` | CodeDemon | done |  |  |
| [#4](https://github.com/1sun12/PyBase/issues/4) | Strangers can use up an account's one-time code emails | 0.2.8 | `fix/0022-otp-mail-cap` | CodeDemon | done |  |  |
| [#5](https://github.com/1sun12/PyBase/issues/5) | A cascade delete sends hidden records to realtime subscribers | 0.2.8 | `fix/0023-cascade-realtime-rules` | CodeDemon | done |  | #21, #23 |
| [#6](https://github.com/1sun12/PyBase/issues/6) | A guest can keep every worker busy with slow filters | 0.2.8 | `fix/0024-parallel-filters` | CodeDemon | done |  | #13 |
| [#7](https://github.com/1sun12/PyBase/issues/7) | The excerpt modifier is very slow on large HTML | 0.2.8 | `fix/0024-excerpt-cost` | Mango | done |  |  |
| [#8](https://github.com/1sun12/PyBase/issues/8) | Long lists of ids are very slow | 0.2.8 | `fix/0024-id-list-cost` | CodeDemon | done |  | #2, #24 |
| [#9](https://github.com/1sun12/PyBase/issues/9) | Views made before 0.2.7 can still read secrets | 0.2.8 | `fix/0025-recheck-stored-views` | CodeDemon | done |  | #11 |
| [#10](https://github.com/1sun12/PyBase/issues/10) | Collections import accepts ids like ../../x | 0.2.8 | `fix/0026-import-ids` | Mango | done |  | #15 |
| [#11](https://github.com/1sun12/PyBase/issues/11) | A view preview can block all writes for 10 seconds | 0.2.8 | `fix/0027-dry-run-lock` | CodeDemon | done |  | #9 |
| [#12](https://github.com/1sun12/PyBase/issues/12) | Passwords over 72 bytes fail without a useful error | 0.2.8 | `fix/0028-long-passwords` | CodeDemon | done |  | #14, #22, #26 |
| [#13](https://github.com/1sun12/PyBase/issues/13) | A filter fails when a deeper relation comes first | 0.2.8 | `fix/0029-join-order` | CodeDemon | done |  | #6, #14 |
| [#14](https://github.com/1sun12/PyBase/issues/14) | Rules and search are wrong for fields with several values | 0.2.8 | `fix/0029-multi-value-json` | CodeDemon | done |  | #12, #13, #22 |
| [#15](https://github.com/1sun12/PyBase/issues/15) | One broken view blocks every collections import | 0.2.8 | `fix/0011-import-broken-view` | Mango | done |  | #10 |
| [#16](https://github.com/1sun12/PyBase/issues/16) | Errors in custom routes are hidden | 0.2.8 | `fix/0014-route-exceptions` | Mango | done |  | #17, #18, #19, #20 |
| [#17](https://github.com/1sun12/PyBase/issues/17) | A custom route hidden by a built-in one gives no warning | 0.2.8 | `fix/0014-shadowed-routes` | Mango | done |  | #16, #18, #19, #20 |
| [#18](https://github.com/1sun12/PyBase/issues/18) | main.py can't import the files next to it | 0.2.8 | `fix/0015-app-imports` | Mango | done |  | #16, #17, #19, #20 |
| [#19](https://github.com/1sun12/PyBase/issues/19) | pybase superuser ignores the data folder set in main.py | 0.2.8 | `fix/0015-superuser-data-dir` | Mango | done |  | #16, #17, #18, #20 |
| [#20](https://github.com/1sun12/PyBase/issues/20) | An app file without `app` starts an empty server | 0.2.8 | `fix/0015-missing-app` | Mango | done |  | #16, #17, #18, #19 |
| [#21](https://github.com/1sun12/PyBase/issues/21) | Deleting the top of a long cascade chain fails | 0.2.8 | `fix/0016-deep-cascade` | CodeDemon | done |  | #5 |
| [#22](https://github.com/1sun12/PyBase/issues/22) | The autogenerate pattern \d{5} produces the text d{5} | 0.2.8 | `fix/0017-autogenerate-escapes` | CodeDemon | done |  | #12, #14 |
| [#23](https://github.com/1sun12/PyBase/issues/23) | An open realtime stream delays shutdown | 0.2.8 | `fix/0018-shutdown-realtime` | CodeDemon | done |  | #5, #27 |
| [#24](https://github.com/1sun12/PyBase/issues/24) | Two outdated comments | 0.2.8 | `docs/0012-stale-comments` | CodeDemon | done |  | #2, #8 |
| [#25](https://github.com/1sun12/PyBase/issues/25) | Test logins with real OAuth2 providers | 0.3.0 | `test/0019-oauth-providers` |  | open | test accounts |  |
| [#26](https://github.com/1sun12/PyBase/issues/26) | Test a real mail server and a full two-step login | 0.3.0 | `test/0019-smtp-and-mfa` |  | open | test accounts | #12 |
| [#27](https://github.com/1sun12/PyBase/issues/27) | Test the nginx and Caddy examples over HTTPS | 0.3.0 | `test/0019-proxies` | Mango | done |  | #23 |
| [#28](https://github.com/1sun12/PyBase/issues/28) | CI follow-ups: lint the workflows, drop an old Node flag | 0.2.8 | `test/0019-ci-followups` | Mango | done |  |  |
| [#54](https://github.com/1sun12/PyBase/issues/54) | Saving a view with a slow query blocks all writes for 10 seconds | 0.2.8 | `fix/0031-view-save-lock` | CodeDemon | done |  | #10, #15 |
| [#55](https://github.com/1sun12/PyBase/issues/55) | Searching json fields for letters like é finds nothing | 0.2.8 | `fix/0032-json-field-search` | CodeDemon | done |  |  |
| [#56](https://github.com/1sun12/PyBase/issues/56) | SIGTERM loses emails that are waiting to be sent | 0.2.8 | `fix/0033-sigterm-cleanup` | CodeDemon | done |  | #27 |
| [#57](https://github.com/1sun12/PyBase/issues/57) | `cascadeDelete: "false"` sent as text deletes the children | 0.2.8 | `fix/0046-field-setting-types` | CodeDemon | done |  | #10, #15, #58 |
| [#58](https://github.com/1sun12/PyBase/issues/58) | url fields accept javascript:// links and domains that aren't allowed | 0.2.8 | `fix/0047-url-checks` | CodeDemon | done |  | #57 |
| [#59](https://github.com/1sun12/PyBase/issues/59) | A header that isn't UTF-8 gives a plain 500 error | 0.2.8 | `fix/0048-header-bytes` | CodeDemon | done |  | #16, #17 |
| [#112](https://github.com/1sun12/PyBase/issues/112) | `:changed` is always true for plain values in json fields | 0.2.8 | `fix/0082-json-changed` | CodeDemon | done |  |  |
| [#114](https://github.com/1sun12/PyBase/issues/114) | Filters through relations reveal hidden records | 0.2.8 | `fix/0083-related-record-leak` | CodeDemon | done |  | #112, #115 |
| [#115](https://github.com/1sun12/PyBase/issues/115) | Hidden emails can be worked out by sorting and filtering | 0.2.8 | `fix/0084-hidden-email-leak` | CodeDemon | done |  | #112, #114 |
| [#116](https://github.com/1sun12/PyBase/issues/116) | `expand` shows whether hidden records point to a record | 0.2.8 | `fix/0085-expand-existence` | CodeDemon | done |  | #118 |
| [#117](https://github.com/1sun12/PyBase/issues/117) | A broken PATCH body shows which records exist | 0.2.8 | `fix/0086-patch-existence` | CodeDemon | done |  |  |
| [#118](https://github.com/1sun12/PyBase/issues/118) | `hide()` in an enrich hook does nothing for superusers | 0.2.8 | `fix/0087-hide-for-superusers` | CodeDemon | done |  | #116 |
| [#119](https://github.com/1sun12/PyBase/issues/119) | A FULL JOIN lets views read passwords and settings | 0.2.8 | `fix/0088-view-using-bypass` | CodeDemon | done |  |  |
| [#120](https://github.com/1sun12/PyBase/issues/120) | An index name can put an index on another table | 0.2.8 | `fix/0089-index-name-escape` | CodeDemon | done |  | #15, #121 |
| [#121](https://github.com/1sun12/PyBase/issues/121) | A collection named `json_each` breaks lists and rules | 0.2.8 | `fix/0090-json-each-name` | CodeDemon | done |  | #15, #120 |
| [#122](https://github.com/1sun12/PyBase/issues/122) | Tokens without an expiry time are accepted | 0.2.8 | `fix/0091-require-exp` | CodeDemon | done |  |  |
| [#123](https://github.com/1sun12/PyBase/issues/123) | Avatar downloads can reach the local network | 0.2.8 | `fix/0092-avatar-network` | CodeDemon | done |  | #124, #125, #126, #101 |
| [#124](https://github.com/1sun12/PyBase/issues/124) | Slow headers of an OAuth2 or avatar server hold a worker forever | 0.2.8 | `fix/0093-oauth2-slow-headers` | CodeDemon | done |  | #123, #125, #126 |
| [#125](https://github.com/1sun12/PyBase/issues/125) | A provider's error text goes into the log unchecked | 0.2.8 | `fix/0094-oauth2-log-text` | CodeDemon | done |  | #123, #124, #126 |
| [#126](https://github.com/1sun12/PyBase/issues/126) | ID tokens that aren't valid yet are accepted | 0.2.8 | `fix/0095-id-token-nbf` | Jal291006 | done |  | #123, #124, #125 |
| [#128](https://github.com/1sun12/PyBase/issues/128) | A subscription request can bring back a login that has ended | 0.2.8 | `fix/0096-realtime-login-race` | CodeDemon | done |  | #129, #130 |
| [#129](https://github.com/1sun12/PyBase/issues/129) | A realtime client that never reads fills the memory | 0.2.8 | `fix/0097-realtime-queue-limit` | CodeDemon | done |  | #128, #130 |
| [#130](https://github.com/1sun12/PyBase/issues/130) | A guest's realtime subscriptions can make every save slow | 0.2.8 | `fix/0098-realtime-filter-cost` | CodeDemon | done |  | #128, #129 |
| [#142](https://github.com/1sun12/PyBase/issues/142) | The queries that check create and manage rules have no time limit | 0.2.8 | `fix/0099-rule-time-limit` | CodeDemon | done |  | #143 |
| [#143](https://github.com/1sun12/PyBase/issues/143) | Back relations in expand can hold a worker for minutes | 0.2.8 | `fix/0100-expand-cost` | CodeDemon | claimed |  | #142 |
| [#144](https://github.com/1sun12/PyBase/issues/144) | Four addresses with slow requests keep everyone else waiting | 0.2.8 | `fix/0101-worker-share` | CodeDemon | done |  | #145 |
| [#145](https://github.com/1sun12/PyBase/issues/145) | Unfinished large requests can fill the memory | 0.2.8 | `fix/0102-body-memory` | CodeDemon | done |  | #144 |
| [#132](https://github.com/1sun12/PyBase/issues/132) | One-time code requests show whether an email has an account | 0.2.8 | `fix/0103-otp-account-leak` | Mango | done | #64 |  |
| [#137](https://github.com/1sun12/PyBase/issues/137) | A cut-off upload is answered with 200 and saves the record without its file | 0.2.8 | `fix/0104-cut-off-upload` | Mango | done | #67 | #16, #17, #144, #145 |
| [#151](https://github.com/1sun12/PyBase/issues/151) | A superuser can remove the unique indexes of `_externalAuths` and `_authOrigins` | 0.2.8 | `fix/0104-system-indexes` | CodeDemon | done |  |  |
| [#157](https://github.com/1sun12/PyBase/issues/157) | Tests spend most of a login on password hashing | 0.2.8 | `test/0105-cheap-test-hashing` | CodeDemon | done |  |  |
| [#160](https://github.com/1sun12/PyBase/issues/160) | The body of an avatar redirect can fill the memory | 0.2.8 | `fix/0106-redirect-memory` | CodeDemon | done |  | #126 |
| [#60](https://github.com/1sun12/PyBase/issues/60) | Attack suite: shared setup | 0.3.0 | `test/0034-attack-setup` | CodeDemon | done |  |  |
| [#61](https://github.com/1sun12/PyBase/issues/61) | Attack suite: reading records you may not see | 0.3.0 | `test/0035-attack-read-rules` | CodeDemon | done | #60 |  |
| [#62](https://github.com/1sun12/PyBase/issues/62) | Attack suite: changing records you may not change | 0.3.0 | `test/0036-attack-write-rules` | Mango | done | #60 |  |
| [#63](https://github.com/1sun12/PyBase/issues/63) | Attack suite: forged and misused tokens | 0.3.0 | `test/0037-attack-tokens` | CodeDemon | done | #60 |  |
| [#64](https://github.com/1sun12/PyBase/issues/64) | Attack suite: login answers and two-step login | 0.3.0 | `test/0038-attack-logins` | Mango | done | #60 |  |
| [#65](https://github.com/1sun12/PyBase/issues/65) | Attack suite: a hostile OAuth2 provider | 0.3.0 | `test/0039-attack-oauth2` | CodeDemon | done | #60 |  |
| [#66](https://github.com/1sun12/PyBase/issues/66) | Attack suite: realtime | 0.3.0 | `test/0040-attack-realtime` | CodeDemon | done | #60 |  |
| [#67](https://github.com/1sun12/PyBase/issues/67) | Attack suite: uploads and downloads | 0.3.0 | `test/0041-attack-files` | Mango | done | #60 |  |
| [#68](https://github.com/1sun12/PyBase/issues/68) | Attack suite: injection through filters, sorting and names | 0.3.0 | `test/0042-attack-injection` | CodeDemon | done | #60 |  |
| [#69](https://github.com/1sun12/PyBase/issues/69) | Attack suite: malformed requests and values | 0.3.0 | `test/0043-attack-bad-input` | Mango | done | #60 |  |
| [#70](https://github.com/1sun12/PyBase/issues/70) | Attack suite: overloading the server | 0.3.0 | `test/0044-attack-overload` | CodeDemon | done | #60 |  |
| [#71](https://github.com/1sun12/PyBase/issues/71) | Attack suite: settings, proxies and crashes | 0.3.0 | `test/0045-attack-settings` | Mango | done | #60 |  |
| [#73](https://github.com/1sun12/PyBase/issues/73) | Store requests and errors in a log database | 0.2.9 | `feat/0050-log-storage` | CodeDemon | done | #16, #17 | #76, #77, #80, #81, #83, #101 |
| [#191](https://github.com/1sun12/PyBase/issues/191) | An endless query in a job keeps the server from stopping or restoring | 0.2.9 | `fix/0107-endless-job` | CodeDemon | done |  | #76, #79 |
| [#192](https://github.com/1sun12/PyBase/issues/192) | Scheduled jobs stop for good when one thread can't be started | 0.2.9 | `fix/0108-job-threads` | CodeDemon | done |  | #76 |
| [#193](https://github.com/1sun12/PyBase/issues/193) | Restoring a damaged backup can break uploads or replace the logs | 0.2.9 | `fix/0109-backup-parts` | CodeDemon | done |  | #79, #80 |
| [#194](https://github.com/1sun12/PyBase/issues/194) | Passwords and line breaks from URLs end up in the logs | 0.2.9 | `fix/0110-log-urls` | CodeDemon | done |  | #74, #195 |
| [#195](https://github.com/1sun12/PyBase/issues/195) | A guest can fill the disk through the request log | 0.2.9 | `fix/0111-log-disk` | CodeDemon | done |  | #77, #194 |
| [#204](https://github.com/1sun12/PyBase/issues/204) | A webhook goes silent for good when one thread can't be started | 0.2.9 | `fix/0112-webhook-threads` | CodeDemon | done |  | #103 |
| [#280](https://github.com/1sun12/PyBase/issues/280) | Demos: a game, a to-do desktop app and a blog on PyBase | 0.3.0 | `feat/0138-demos` | 1sun12 | done |  |  |
| [#276](https://github.com/1sun12/PyBase/issues/276) | Test password fields in realtime filters, and correct two lines of the docs | 0.2.9 | `test/0136-realtime-password-filter` | 1sun12 | done |  |  |
| [#274](https://github.com/1sun12/PyBase/issues/274) | Remove two pieces of duplicate code | 0.2.9 | `refactor/0135-duplicates` | 1sun12 | done |  |  |
| [#272](https://github.com/1sun12/PyBase/issues/272) | Dashboard: half-typed webhooks get lost, and clearing the logs can leave another page | 0.2.9 | `fix/0134-webhook-edits` | 1sun12 | done |  |  |
| [#270](https://github.com/1sun12/PyBase/issues/270) | Dashboard: large numbers in a json field are rounded | 0.2.9 | `fix/0133-large-json-numbers` | 1sun12 | done |  |  |
| [#268](https://github.com/1sun12/PyBase/issues/268) | A filter can read the hash of a password field | 0.2.9 | `fix/0132-password-filter` | 1sun12 | done |  |  |
| [#265](https://github.com/1sun12/PyBase/issues/265) | Dashboard: input can get lost in the settings and in a record | 0.2.9 | `fix/0131-lost-input` | 1sun12 | done |  |  |
| [#264](https://github.com/1sun12/PyBase/issues/264) | Behind an https proxy, a redirect for a slash leads to http | 0.2.9 | `fix/0130-https-redirects` | 1sun12 | done |  |  |
| [#259](https://github.com/1sun12/PyBase/issues/259) | An encoded slash at the end of an address can lead to another place | 0.2.9 | `fix/0129-slash-redirects` | 1sun12 | done |  |  |
| [#250](https://github.com/1sun12/PyBase/issues/250) | test_realtime_options fails on slow machines | 0.2.9 | `test/0125-realtime-options` | 1sun12 | done |  |  |
| [#248](https://github.com/1sun12/PyBase/issues/248) | Dashboard: wrong result of a restore, and a deleted webhook is "Saved." | 0.2.9 | `fix/0124-restore-and-webhook-messages` | 1sun12 | done |  |  |
| [#238](https://github.com/1sun12/PyBase/issues/238) | Lowest pytest version is too low, and SMTP defaults in the docs are wrong | 0.2.9 | `chore/0123-pytest-and-email-docs` | 1sun12 | done |  |  |
| [#236](https://github.com/1sun12/PyBase/issues/236) | Dashboard: unsaved edits of a collection can get lost | 0.2.9 | `fix/0122-dashboard-edits` | 1sun12 | done | #91 | #91 |
| [#235](https://github.com/1sun12/PyBase/issues/235) | Rare cases lose a new file or save a record twice | 0.2.9 | `fix/0121-record-files` | 1sun12 | done |  |  |
| [#233](https://github.com/1sun12/PyBase/issues/233) | Small mistakes in the listen address, jobs, backups, views and the release workflow | 0.2.9 | `fix/0120-small-mistakes` | 1sun12 | done |  |  |
| [#231](https://github.com/1sun12/PyBase/issues/231) | Excerpts lose text, and new thumbnails can be served empty | 0.2.9 | `fix/0119-excerpts-and-thumbs` | 1sun12 | done |  |  |
| [#229](https://github.com/1sun12/PyBase/issues/229) | A batch and IPv6 addresses get around rate limits | 0.2.9 | `fix/0118-rate-limits` | 1sun12 | done |  |  |
| [#220](https://github.com/1sun12/PyBase/issues/220) | Changes of collections and settings at the same time can get lost | 0.2.9 | `fix/0114-lost-settings` | 1sun12 | done |  |  |
| [#208](https://github.com/1sun12/PyBase/issues/208) | Changes of a record can get lost without an error | 0.2.9 | `fix/0113-record-saves` | CodeDemon | done |  |  |
| [#223](https://github.com/1sun12/PyBase/issues/223) | A rate limit moves to the wrong collection when several are renamed at once | 0.2.9 | `fix/0114-rate-limit-renames` | 1sun12 | done |  | #83, #220 |
| [#225](https://github.com/1sun12/PyBase/issues/225) | A very long time in the settings deletes every log or stops the clean-up | 0.2.9 | `fix/0115-cleanup-durations` | 1sun12 | done |  | #77 |
| [#227](https://github.com/1sun12/PyBase/issues/227) | A backup can fill the disk, so that no record can be saved | 0.2.9 | `fix/0116-backup-disk` | 1sun12 | done |  | #78, #80 |
| [#253](https://github.com/1sun12/PyBase/issues/253) | An uploaded script can run in the dashboard | 0.3.0 | `fix/0125-uploaded-scripts` | 1sun12 | done | #106 |  |
| [#256](https://github.com/1sun12/PyBase/issues/256) | A link can make "Delete record" delete the whole collection | 0.3.0 | `fix/0127-dots-in-links` | 1sun12 | done | #89 |  |
| [#74](https://github.com/1sun12/PyBase/issues/74) | Read, count and clear logs over the API | 0.2.9 | `feat/0051-logs-api` | Mango | done | #73 |  |
| [#76](https://github.com/1sun12/PyBase/issues/76) | Run Python functions on a schedule | 0.2.9 | `feat/0052-scheduled-jobs` | Mango | done | #56 | #73, #77, #79, #80, #82, #83, #86, #101 |
| [#77](https://github.com/1sun12/PyBase/issues/77) | Clean up logs, codes and databases on a schedule | 0.2.9 | `feat/0053-cleanup-jobs` | Mango | done | #73, #76 | #73, #76, #80, #83, #101 |
| [#78](https://github.com/1sun12/PyBase/issues/78) | Create, download, upload and delete backups | 0.2.9 | `feat/0054-backups` | CodeDemon | done | #73 | #79, #80, #81 |
| [#79](https://github.com/1sun12/PyBase/issues/79) | Restore a backup | 0.2.9 | `feat/0055-restore` | CodeDemon | done | #78, #56 | #76, #78, #80, #82, #86 |
| [#80](https://github.com/1sun12/PyBase/issues/80) | Make backups on a schedule | 0.2.9 | `feat/0056-scheduled-backups` | Mango | done | #76, #78 | #73, #76, #77, #78, #79, #81, #83, #101 |
| [#81](https://github.com/1sun12/PyBase/issues/81) | Limit superusers to chosen IP addresses | 0.2.9 | `feat/0057-superuser-ips` | CodeDemon | done | #19 | #73, #78, #80, #82, #83, #101 |
| [#82](https://github.com/1sun12/PyBase/issues/82) | Run migration files | 0.2.9 | `feat/0058-migrations` | CodeDemon | done | #18, #19, #20 | #76, #79, #81, #83, #86, #101 |
| [#83](https://github.com/1sun12/PyBase/issues/83) | Write the collections into a migration file | 0.2.9 | `feat/0059-collections-snapshot` | Mango | done | #82, #10, #15, #54 | #73, #76, #77, #80, #81, #82, #101 |
| [#84](https://github.com/1sun12/PyBase/issues/84) | Show proxy and backup details in the health check | 0.2.9 | `feat/0060-health-details` | Mango | done | #78 |  |
| [#99](https://github.com/1sun12/PyBase/issues/99) | Run SQL queries over the API | 0.2.9 | `feat/0075-sql-api` | CodeDemon | done | #73, #81 |  |
| [#101](https://github.com/1sun12/PyBase/issues/101) | Send webhooks when records change | 0.2.9 | `feat/0077-webhooks` | CodeDemon | done | #56, #81 | #73, #76, #77, #80, #81, #82, #83, #103 |
| [#103](https://github.com/1sun12/PyBase/issues/103) | Webhooks: retries and history | 0.2.9 | `feat/0078-webhook-retries` | Mango | done | #73, #77, #101 | #101 |
| [#85](https://github.com/1sun12/PyBase/issues/85) | Sketch the dashboard | 0.3.0 |  | CodeDemon | done |  |  |
| [#86](https://github.com/1sun12/PyBase/issues/86) | Dashboard: login and page frame | 0.3.0 | `feat/0062-dashboard-frame` | CodeDemon | done | sketch approved (#85) | #76, #79, #82 |
| [#87](https://github.com/1sun12/PyBase/issues/87) | Test the dashboard in a real browser | 0.3.0 | `test/0063-dashboard-browser` | cvprochaska-web | done | #86, sketch approved (#85) | #97 |
| [#88](https://github.com/1sun12/PyBase/issues/88) | Dashboard: browse records | 0.3.0 | `feat/0064-dashboard-records` | cvprochaska-web | done | #86, sketch approved (#85) |  |
| [#89](https://github.com/1sun12/PyBase/issues/89) | Dashboard: create and edit records (the list can already delete them) | 0.3.0 | `feat/0065-dashboard-record-form` | CodeDemon | done | #88, sketch approved (#85) |  |
| [#90](https://github.com/1sun12/PyBase/issues/90) | Dashboard: collections, fields and indexes | 0.3.0 | `feat/0066-dashboard-collections` | CodeDemon | done | #86, sketch approved (#85) | #91, #92 |
| [#91](https://github.com/1sun12/PyBase/issues/91) | Dashboard: API rules and view queries | 0.3.0 | `feat/0067-dashboard-rules` | Mango | done | #90, sketch approved (#85) | #90, #92 |
| [#92](https://github.com/1sun12/PyBase/issues/92) | Dashboard: login options of a collection | 0.3.0 | `feat/0068-dashboard-auth-options` | CodeDemon | done | #90, sketch approved (#85) | #90, #91 |
| [#93](https://github.com/1sun12/PyBase/issues/93) | Dashboard: settings | 0.3.0 | `feat/0069-dashboard-settings` | Mango | done | #86, #81, sketch approved (#85) |  |
| [#94](https://github.com/1sun12/PyBase/issues/94) | Dashboard: logs | 0.3.0 | `feat/0070-dashboard-logs` | Mango | done | #86, #74, sketch approved (#85) |  |
| [#95](https://github.com/1sun12/PyBase/issues/95) | Dashboard: backups and jobs | 0.3.0 | `feat/0071-dashboard-backups` | Mango | done | #86, #79, #80, sketch approved (#85) |  |
| [#100](https://github.com/1sun12/PyBase/issues/100) | Dashboard: SQL console | 0.3.0 | `feat/0076-dashboard-sql` | Mango | done | #86, #87, #99, sketch approved (#85) |  |
| [#104](https://github.com/1sun12/PyBase/issues/104) | Dashboard: webhooks | 0.3.0 | `feat/0079-dashboard-webhooks` | Mango | done | #86, #87, #103, sketch approved (#85) |  |
| [#105](https://github.com/1sun12/PyBase/issues/105) | Attack suite: backups, logs, jobs, migrations, webhooks and SQL | 0.3.0 | `test/0080-attack-operations` | CodeDemon | done | #60, all of 0.2.9 |  |
| [#106](https://github.com/1sun12/PyBase/issues/106) | Attack suite: the dashboard | 0.3.0 | `test/0081-attack-dashboard` | CodeDemon | done | #60, #87, all dashboard pages |  |
| [#96](https://github.com/1sun12/PyBase/issues/96) | Docs for 0.3.0 | 0.3.0 | `docs/0072-docs-0.3.0` | Mango | done | all dashboard pages | #97 |
| [#97](https://github.com/1sun12/PyBase/issues/97) | Get the package ready for PyPI | 0.3.0 | `chore/0073-pypi-package` | CodeDemon | in review | #28 | #87, #96 |
| [#98](https://github.com/1sun12/PyBase/issues/98) | Bring the wiki up to date | 0.3.0 |  | CodeDemon | claimed | #96, OK for the wiki push |  |
