# Ticket tracker

Who works on what, until every contributor has their own GitHub account here. This file lives only on the `tracker` branch. How to claim, update and release a ticket is in [`AGENTS.md`](https://github.com/1sun12/PyBase/blob/main/AGENTS.md#temporary-claim-a-ticket-in-the-tracker).

- **Who** is a nickname. This page is public, so don't use real names or email addresses.
- **State** is `open`, `claimed`, `in review` or `done`.
- **Shares files with** lists tickets that change the same files. Talk to whoever has them before you start.

| Issue | Ticket | Branch | Who | State | Shares files with |
| --- | --- | --- | --- | --- | --- |
| [#2](https://github.com/1sun12/PyBase/issues/2) | A field pattern can take exponential time | `fix/0020-pattern-engine` | CodeDemon | done | #8, #24 |
| [#3](https://github.com/1sun12/PyBase/issues/3) | Password guessing spread over many addresses isn't limited | `fix/0021-per-account-login-limit` | CodeDemon | done |  |
| [#4](https://github.com/1sun12/PyBase/issues/4) | Strangers can use up an account's one-time code emails | `fix/0022-otp-mail-cap` | CodeDemon | done |  |
| [#5](https://github.com/1sun12/PyBase/issues/5) | A cascade delete sends hidden records to realtime subscribers | `fix/0023-cascade-realtime-rules` | CodeDemon | done | #21, #23 |
| [#6](https://github.com/1sun12/PyBase/issues/6) | A guest can keep every worker busy with slow filters | `fix/0024-parallel-filters` | CodeDemon | done | #13 |
| [#7](https://github.com/1sun12/PyBase/issues/7) | The excerpt modifier is very slow on large HTML | `fix/0024-excerpt-cost` | Mango | claimed |  |
| [#8](https://github.com/1sun12/PyBase/issues/8) | Long lists of ids are very slow | `fix/0024-id-list-cost` | CodeDemon | done | #2, #24 |
| [#9](https://github.com/1sun12/PyBase/issues/9) | Views made before 0.2.7 can still read secrets | `fix/0025-recheck-stored-views` | CodeDemon | done | #11 |
| [#10](https://github.com/1sun12/PyBase/issues/10) | Collections import accepts ids like ../../x | `fix/0026-import-ids` | Mango | in review | #15 |
| [#11](https://github.com/1sun12/PyBase/issues/11) | A view preview can block all writes for 10 seconds | `fix/0027-dry-run-lock` | CodeDemon | done | #9 |
| [#12](https://github.com/1sun12/PyBase/issues/12) | Passwords over 72 bytes fail without a useful error | `fix/0028-long-passwords` | CodeDemon | done | #14, #22, #26 |
| [#13](https://github.com/1sun12/PyBase/issues/13) | A filter fails when a deeper relation comes first | `fix/0029-join-order` | CodeDemon | done | #6, #14 |
| [#14](https://github.com/1sun12/PyBase/issues/14) | Rules and search are wrong for fields with several values | `fix/0029-multi-value-json` | CodeDemon | done | #12, #13, #22 |
| [#15](https://github.com/1sun12/PyBase/issues/15) | One broken view blocks every collections import | `fix/0011-import-broken-view` | Mango | in review | #10 |
| [#16](https://github.com/1sun12/PyBase/issues/16) | Errors in custom routes are hidden | `fix/0014-route-exceptions` | Mango | claimed | #17, #18, #19, #20 |
| [#17](https://github.com/1sun12/PyBase/issues/17) | A custom route hidden by a built-in one gives no warning | `fix/0014-shadowed-routes` | Mango | claimed | #16, #18, #19, #20 |
| [#18](https://github.com/1sun12/PyBase/issues/18) | main.py can't import the files next to it | `fix/0015-app-imports` | Mango | claimed | #16, #17, #19, #20 |
| [#19](https://github.com/1sun12/PyBase/issues/19) | pybase superuser ignores the data folder set in main.py | `fix/0015-superuser-data-dir` | Mango | claimed | #16, #17, #18, #20 |
| [#20](https://github.com/1sun12/PyBase/issues/20) | An app file without `app` starts an empty server | `fix/0015-missing-app` | Mango | claimed | #16, #17, #18, #19 |
| [#21](https://github.com/1sun12/PyBase/issues/21) | Deleting the top of a long cascade chain fails | `fix/0016-deep-cascade` | CodeDemon | done | #5 |
| [#22](https://github.com/1sun12/PyBase/issues/22) | The autogenerate pattern \d{5} produces the text d{5} | `fix/0017-autogenerate-escapes` | CodeDemon | done | #12, #14 |
| [#23](https://github.com/1sun12/PyBase/issues/23) | An open realtime stream delays shutdown | `fix/0018-shutdown-realtime` | CodeDemon | done | #5, #27 |
| [#24](https://github.com/1sun12/PyBase/issues/24) | Two outdated comments | `docs/0012-stale-comments` | CodeDemon | done | #2, #8 |
| [#25](https://github.com/1sun12/PyBase/issues/25) | Test logins with real OAuth2 providers | `test/0019-oauth-providers` |  | open |  |
| [#26](https://github.com/1sun12/PyBase/issues/26) | Test a real mail server and a full two-step login | `test/0019-smtp-and-mfa` |  | open | #12 |
| [#27](https://github.com/1sun12/PyBase/issues/27) | Test the nginx and Caddy examples over HTTPS | `test/0019-proxies` |  | open | #23 |
| [#28](https://github.com/1sun12/PyBase/issues/28) | CI follow-ups: lint the workflows, drop an old Node flag | `test/0019-ci-followups` | Mango | claimed |  |
| [#54](https://github.com/1sun12/PyBase/issues/54) | Saving a view with a slow query blocks all writes for 10 seconds | `fix/0031-view-save-lock` | CodeDemon | claimed | #10, #15 |
| [#55](https://github.com/1sun12/PyBase/issues/55) | Searching json fields for letters like é finds nothing | `fix/0032-json-field-search` | CodeDemon | claimed |  |
| [#56](https://github.com/1sun12/PyBase/issues/56) | SIGTERM loses emails that are waiting to be sent | `fix/0033-sigterm-cleanup` | CodeDemon | claimed | #27 |
| [#57](https://github.com/1sun12/PyBase/issues/57) | `cascadeDelete: "false"` sent as text deletes the children | `fix/0046-field-setting-types` | CodeDemon | claimed | #10, #15, #58 |
| [#58](https://github.com/1sun12/PyBase/issues/58) | url fields accept javascript:// links and domains that aren't allowed | `fix/0047-url-checks` | CodeDemon | claimed | #57 |
| [#59](https://github.com/1sun12/PyBase/issues/59) | A header that isn't UTF-8 gives a plain 500 error | `fix/0048-header-bytes` | CodeDemon | claimed | #16, #17 |
| [#60](https://github.com/1sun12/PyBase/issues/60) | Attack suite: shared setup | `test/0034-attack-setup` | CodeDemon | claimed |  |
| [#61](https://github.com/1sun12/PyBase/issues/61) | Attack suite: reading records you may not see | `test/0035-attack-read-rules` | CodeDemon | claimed |  |
| [#62](https://github.com/1sun12/PyBase/issues/62) | Attack suite: changing records you may not change | `test/0036-attack-write-rules` | Mango | claimed |  |
| [#63](https://github.com/1sun12/PyBase/issues/63) | Attack suite: forged and misused tokens | `test/0037-attack-tokens` | CodeDemon | claimed |  |
| [#64](https://github.com/1sun12/PyBase/issues/64) | Attack suite: login answers and two-step login | `test/0038-attack-logins` | Mango | claimed |  |
| [#65](https://github.com/1sun12/PyBase/issues/65) | Attack suite: a hostile OAuth2 provider | `test/0039-attack-oauth2` | CodeDemon | claimed |  |
| [#66](https://github.com/1sun12/PyBase/issues/66) | Attack suite: realtime | `test/0040-attack-realtime` | CodeDemon | claimed |  |
| [#67](https://github.com/1sun12/PyBase/issues/67) | Attack suite: uploads and downloads | `test/0041-attack-files` | Mango | claimed |  |
| [#68](https://github.com/1sun12/PyBase/issues/68) | Attack suite: injection through filters, sorting and names | `test/0042-attack-injection` | CodeDemon | claimed |  |
| [#69](https://github.com/1sun12/PyBase/issues/69) | Attack suite: malformed requests and values | `test/0043-attack-bad-input` | Mango | claimed |  |
| [#70](https://github.com/1sun12/PyBase/issues/70) | Attack suite: overloading the server | `test/0044-attack-overload` | CodeDemon | claimed |  |
| [#71](https://github.com/1sun12/PyBase/issues/71) | Attack suite: settings, proxies and crashes | `test/0045-attack-settings` | Mango | claimed |  |
