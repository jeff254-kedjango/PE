# M5.2 WS1 — Final Security Hardening, Bandit Closure and Milestone Completion

> **Reader's note, 2026-12-04.** This is a historical report and is left as written. Where it says that D-1 or D-2 are open, that no admission policy or validation row is installed, or that automatic matching does not exist: **D-1 — APPROVED, 4 December 2026**, **D-2 — APPROVED, 4 December 2026**, **D-3 — DEFERRED**; migration `0015` installs the policies, the authorisation and the automatic mode ([12 §14](../12-m5-2-identity-operations.md#14-owner-decisions-d-1-and-d-2-2026-12-04)).

**Outcome: `M5.2 WS1 TECHNICAL CLOSURE COMPLETE — OWNER DECISIONS RECORDED`.**

The last five Bandit findings, all in `dev/scripts/download_m3_inputs.py`, are closed. Four are **fixed in code**:
B110 and the three B310. The fourth B310 fix includes a real weakness in how the URL is chosen and how large a
download may be. The fifth (B311, retry jitter) is a **verified false positive**: it carries a rule-specific reason,
is recorded in the suppression inventory and is covered by a test. Every configured gate exits 0 on the final tree:
`sast-bandit`, `sast-nosec-audit`, `sast-ruff`, both secret scans, `ci/tests`, M3 QA (58 tests) and the new
downloader regression suite (51 tests). The Bandit baseline is byte-identical (SHA-256 `2edbd94c…6d37b`). No floor,
baseline, rule or assertion was lowered or removed. The owner decisions that are not this task's to take are
listed in §12. None of them was decided here, and none blocks the technical closure.

Nothing was staged, committed or pushed.

---

## 1. Identity and tree state

| | |
|---|---|
| Repository path | `/home/christinendungu/src/PE` (the only worktree; no other checkout was used) |
| Branch | `main` |
| Starting HEAD | `d3539c21ad256f27e3a2c01a98c258eee50f6cb6` ("security(m5.2): checkpoint residual hardening", parent `d55b59e`) |
| Final HEAD | `d3539c21ad256f27e3a2c01a98c258eee50f6cb6`: unchanged, no commit was made |
| Initial tree | clean (`git status --porcelain` empty), 0 stash entries, 0 PEM files in `dev/keys` (`evidence/00-startup.txt`) |
| Final tree | 4 modified files and 1 new file, all uncommitted (§2); nothing staged |
| Start-up discrepancy | the brief gives `d3539c2` vs its parent as 7,124 insertions / 1,745 deletions; git reports 76 files, 6,829 insertions, 1,450 deletions. Recorded, not "corrected" |

## 2. Changed-file inventory

| File | Change | Lines (+/−) | SHA-256 at d3539c2 | SHA-256 final |
|---|---|---|---|---|
| `dev/scripts/download_m3_inputs.py` | the remediation (§3, §4) | +347 / −37 | `286277621fe35cd4…c4edc8` | `3219ec146a8ad522…d7afd6` |
| `dev/scripts/tests/test_download_m3_inputs.py` | **new**: 51 regression tests (§6) | 770 lines | (absent) | `d7e4cacca5f31ff0…5267f` |
| `ci/test-backend.sh` | a step was added so CI runs the new tests (`m3-downloader-unittest`, Twin job, after `m3qa-unittest`); no other step changed | +6 / −1 | `765e620a7dd8ebec…6926c` | `f16ef776274790eb…6773b` |
| `ci/security/bandit-closure-ledger.json` | the five downloader rows closed, with root cause, input path, exploitability, change, test and result; counts recomputed | +49 / −19 | `4a178c4aa17aaa19…84a090` | `c0e84e0e90098c20…052b8` |
| `ci/security/nosec-inventory.json` | one entry added: `download_m3_inputs.py / B311`, count 1, `REVIEWED: …` | +7 / −0 | `ff55f24a56eca2c9…fafcd1` | `2570ae5a6109c2d6…04568` |
| this report; a pointer in `ws1-final-security-closure-report.md`; an update section in `owner-decision-register.md` | documentation | — | — | evidence manifest (§14) |

**Why the CI step (a small helper outside the downloader itself).** The existing tests under `dev/scripts/tests`
are not run by any CI script: `grep` finds no reference to them. Without the step, the new regression tests would
guard nothing. The step uses the system Python and the standard library only, and `-p` selects this file alone
(the sibling suite needs GDAL). No new dependency was introduced.

**Not changed:** `ci/baselines/*` (bandit, ruff, test floors), `.gitleaks.toml`, `.gitleaksignore`, every A/B evidence
directory, the real data root `~/.local/share/pe-m3-inputs/` (only read), `dev/keys`, every database grant, every
application outside the downloader.

## 3. The five findings

| # | Rule | Location at d3539c2 | Disposition | Final location |
|---|---|---|---|---|
| 1 | B110 try/except/pass | `retry_delay()` :111 | **fixed** (no suppression) | `:361-380` |
| 2 | B311 random | `retry_delay()` :113 | **verified false positive**: `# nosec B311: <reason>`, inventory REVIEWED, test | `:379` |
| 3 | B310 urlopen | `fetch_bytes()` :121 | **fixed** | `:383-412` |
| 4 | B310 urlopen | `head_size()` :149 | **fixed** (real weakness) | `:414-435` |
| 5 | B310 urlopen | `download_resumable()` :296 | **fixed** (real weakness) | `:546-697` |

**1 — B110.**
- *Root cause.* The HTTP-date parse of `Retry-After` was wrapped in `except Exception: pass`. That hid every failure,
  programming errors included, and dropped the remote header without a trace. There was also a related defect:
  `float("nan")` parses, so a header of `nan` reached `time.sleep(nan)`, which raises `ValueError`, and the retry
  failed instead of waiting.
- *Input path.* The `Retry-After` header of a 408/425/429/5xx response → `fetch_bytes` / `head_size` /
  `download_resumable` → `retry_delay()`.
- *Exploitability.* No security boundary is involved. A server could only influence the wait, which was already
  bounded to 1–180 s.
- *Fix.* The handler now catches only `(TypeError, ValueError, OverflowError, IndexError)`, the exceptions the parse
  can raise. The ignored value is logged at DEBUG, truncated to 64 characters and repr-escaped. Non-finite numbers
  are ignored the same way.
- *Tests.* `RetryDelay.test_unparsable_retry_after_is_logged_and_the_backoff_applies` and
  `…test_parsable_retry_after_is_honoured_and_bounded`. `PreFixBehaviour.test_unparsable_retry_after_is_not_silently_dropped`
  **fails on d3539c2** and passes now.

**2 — B311.**
- *Root cause.* `random.uniform(0.0, 2.0)` is the jitter added to a retry backoff so that retries do not synchronise.
- *Security relevance.* None. The value is never a secret, token, identifier, nonce or file name, and it is never
  disclosed. Predicting it only predicts a delay the client chooses for itself, so a CSPRNG would add nothing.
- *Disposition.* A one-line `# nosec B311:` with the reason. The inventory records `count 1` with a `REVIEWED:`
  conclusion, so the suppression stays visible to `sast-nosec-audit` (`bandit --ignore-nosec` reports it and the
  inventory accounts for it).
- *Test.* `RetryDelay.test_jitter_is_bounded_backoff_and_the_only_use_of_random`: the jitter is bounded for attempts
  1, 2, 3 and 10, and the source contains exactly one `random.` use, which is in `retry_delay`.

**3 — B310, `fetch_bytes()`.**
- *Root cause.* `urllib.request.urlopen` uses the default opener: http, https, file, ftp, data and proxy handlers,
  and redirects followed to any http/https/ftp host with no address check.
- *Input path.* The callers pass https constants (`GEBOUNDARIES_API`, `CHIRPS_INDEX`, `CHIRPS_README`), but the
  servers' redirects are remote input.
- *Exploitability.* Measured on d3539c2: `fetch_bytes(<file:// URL>)` **returned the local file's bytes**. Abuse
  needs a compromised or hijacked approved server, or a network attacker injecting a redirect: plain-http redirects
  were followed. Medium-low.
- *Fix.* The common policy path (§4).
- *Tests.* `UrlPolicy.*`, `AddressPolicy.*`, `DownloadFlow.test_disallowed_url_is_never_contacted` and
  `SizeLimits.test_metadata_limit_exact_and_plus_one`. `PreFixBehaviour.test_file_url_is_not_fetched` **fails on
  d3539c2**.

**4 — B310, `head_size()`: a real weakness.**
- *Root cause.* The URL is the geoBoundaries API's `staticDownloadLink`, a field of a remote JSON document that was
  checked only for being non-empty. The API therefore chose the HEAD request's destination: any scheme, any host.
  The remote choice is real: between the acquisition (`github.com/…/raw/9469f09/…`) and 2026-11-30, the API changed
  the link's host to `www.geoboundaries.org/data/snapshots/…` (§5).
- *Exploitability.* Measured on d3539c2: `head_size("http://127.0.0.1:<port>/…")` **contacted the local server**. This
  is an SSRF-shaped weakness from the build host. Medium.
- *Fix.* The policy path. A refused destination gets no size estimate and a warning; its download is refused and
  reported per item.
- *Tests.* `Diagnostics.test_head_size_of_refused_destination_is_skipped_with_a_warning` and
  `DownloadFlow.test_disallowed_url_is_never_contacted`. `PreFixBehaviour.test_plain_http_to_loopback_is_not_contacted`
  **fails on d3539c2**.

**5 — B310, `download_resumable()`: a real weakness.**
- *Root cause.* The same remote-chosen URLs: `staticDownloadLink`, and the CHIRPS links taken from the remote
  directory index (`urljoin` keeps an absolute href's own scheme and host). The function followed any redirect,
  checked no address, and had **no size limit**, so a response of any length was written to disk. Only the
  free-space check between items stopped it.
- *Exploitability.* SSRF to internal addresses, plain-http downloads, and disk exhaustion. Medium. Measured on
  d3539c2: the function opened `file://` URLs. It then failed only because a file response has no HTTP status
  ("Unexpected HTTP status None") and was retried. It refused nothing on purpose.
- *Fix.*
  - The policy path (§4).
  - A finite per-source limit, enforced on the declared size and again while streaming.
  - `stage_download` refuses any source that has no recorded limit.
  - `chirps_listing()` uses a link only if it names a file directly inside the official index directory.
- *Tests.* `DownloadFlow.*`, `SizeLimits.*`, `TimeoutsAndInterruptions.*` and `Diagnostics.*`.

Bandit 1.9.4 on the file: **5 findings at d3539c2** (B110 111, B311 113, B310 121/149/296), **0 now**, and 1 with
`--ignore-nosec` (B311 at 379). Evidence: `evidence/gates/bandit-before-after.txt`.

## 4. The controls implemented (brief §4.1 A–G)

Every request goes through `open_url()` (:322), the file's only request path. No `urllib.request.urlopen` remains,
and a test asserts this.

| Control | Implementation |
|---|---|
| A. Scheme and URL | `validate_url()` (:147) refuses all of the following: any scheme other than `https`; a malformed URL (empty, over 2,048 characters, non-ASCII including homographs, whitespace or control characters, backslash, unparseable or out-of-range port, no host); user information (`user:pw@`, `user@`, `:pw@`); IP literals (v4, v6); any port other than 443; dot segments, including percent-encoded ones; a path outside the host's approved prefixes |
| B. Allowlist | `ALLOWED_SOURCES` (:99): **exact** host names (dictionary lookup, no suffix or sub-domain matching) and a path prefix per host (§5) |
| C. Redirects | `_PolicyRedirectHandler` (:290): every target goes through `validate_url()` before it is requested. HTTPS→HTTP, foreign host, IP literal and file/ftp targets are refused. Five redirects are followed; the 6th is refused before it is requested. A redirect to an approved host is resolved and address-checked like any other connection |
| D. SSRF | `resolve_destination()` (:212) and `address_refusal()` (:187): the name is resolved (A and AAAA) once per connection. **Every** answer must be globally routable unicast; if one answer is loopback, private, link-local, multicast, unspecified, reserved, shared (100.64/10), documentation or benchmarking, the destination is refused. IPv4-mapped, NAT64 (64:ff9b::/96), 6to4 and Teredo forms are judged by their embedded IPv4 address too. A name that does not resolve is refused. `_PolicyHTTPSConnection` (:253) connects to **the validated address**: it never looks the name up a second time |
| TLS | `_TLS_CONTEXT = ssl.create_default_context()` (CERT_REQUIRED, check_hostname), `server_hostname=<URL host>`. Verification is never relaxed |
| E. Timeouts | **Both** are enforced. Connect: `CONNECT_TIMEOUT_S = 10`, per validated address. Read inactivity: at most `MAX_READ_TIMEOUT_S = 30` (the socket timeout applies to each read, so it is an inactivity timeout, not a total-duration limit). `--timeout` now defaults to 30 and accepts 5–30; `--metadata-timeout` accepts 3–30. Observed live: 10.04 s connect timeout to the unreachable CHC host (§8) |
| F. Size | `DOWNLOAD_LIMITS` (:124), §5. Three checks: a declared size (Content-Length, Content-Range total, or resume offset + length) above the limit is refused **before any byte is written**; while streaming, at most `limit − written + 1` bytes are read, and an overrun is refused before it is written; the refused `.part` is removed. Metadata responses keep their in-memory caps |
| G. Integrity and diagnostics | The `.part` + Range + `os.replace` design is unchanged: an interrupted or stalled transfer is never promoted, and resume still works. Refusals (`RefusedDownload`: `UnsafeURLError`, `DownloadSizeError`) are **not retried**. Logs and messages show URLs through `redact_url()`: user information is replaced by `<credentials-removed>`, the query by `<redacted>`, and control characters by `?`. Refusal messages name the reason and the redacted URL |
| Proxies | No `ProxyHandler`. A proxy would hide the real destination from the address checks. No proxy variable is set on this host (0 found) |

## 5. Approved sources, size limits, and their evidence

Observations were made on 2026-11-30 between 11:24 and 11:48 UTC over HTTPS with automatic redirects disabled
(`evidence/sources/redirect-chains.txt`). The real acquisition record (`~/.local/share/pe-m3-inputs/manifest.json`,
1,647 files) was read only.

| Host (exact) | Path prefixes | Why it is approved | Evidence |
|---|---|---|---|
| `www.geoboundaries.org` | `/api/current/gbOpen/KEN/ADM1/` | `GEBOUNDARIES_API`, the metadata JSON | 200, 2,098 bytes, no redirect; boundaryID `KEN-ADM1-32016919`, ISO KEN, type ADM1 |
| `www.geoboundaries.org` | `/data/snapshots/` | the API's **current** `staticDownloadLink` (`/data/snapshots/1c423398…/gbOpen/KEN/ADM1/geoBoundaries-KEN-ADM1-all.zip`). The next path segment is a content hash, so this is the narrowest prefix possible | 200 direct, 6,029,757 bytes; downloaded through the hardened code: valid ZIP (central directory and every member CRC), SHA-256 `65292d44…d89b9ca3` |
| `github.com` | `/wmgeolab/geoBoundaries/` | the `staticDownloadLink` of the release in the acquisition record (`/wmgeolab/geoBoundaries/raw/9469f09/…`) | 302 → `media.githubusercontent.com` |
| `media.githubusercontent.com` | `/media/wmgeolab/geoBoundaries/` | the redirect target (Git LFS) | 200, 5,728,988 bytes; downloaded through the hardened code: **byte-identical to the acquired file** (SHA-256 `61801055…91edce2`) |
| `data.hydrosheds.org` | `/file/hydrobasins/`, `/file/HydroRIVERS/` | `HYDROBASINS_URL`, `HYDRORIVERS_URL` | 200 direct: 549,296,874 and 116,303,789 bytes, equal to the manifest |
| `data.chc.ucsb.edu` | `/products/CHIRPS/v3.0/` | `CHIRPS_INDEX`, `CHIRPS_README` and the TIFFs (the index directory) | **unreachable from this host**: HEAD timed out at 20 s, curl at 30 s, and the live run at 10 s per attempt. No Wayback snapshot. The host is the URL already in the code, not a new one |

`raw.githubusercontent.com` was not observed in any chain and is not approved; a test refuses it.

| Source key | Largest verified legitimate artifact | Limit (+25 %, rounded up to whole MiB) |
|---|---|---|
| `geoboundaries_ken_adm1` | 6,029,757 B (the current API link; the acquired release is 5,728,988 B) | **8 MiB** (8,388,608 B) |
| `hydrobasins_africa_v1c` | 549,296,874 B | **655 MiB** (686,817,280 B) |
| `hydrorivers_africa_v10` | 116,303,789 B | **139 MiB** (145,752,064 B) |
| `chirps_v3_monthly_africa` | **not observed**. Derived bound: one monthly Africa GeoTIFF is 1500 × 1600 float32 (documented in wmo-raf/georiva-source-chirps issue #18) = 9,600,000 B of raster before LZW compression | **12 MiB** (12,582,912 B) |
| metadata: geoBoundaries API | 2,098 B | 1 MiB |
| metadata: CHIRPS index / README | **not observable** (host unreachable) | the existing caps of 15 MiB / 5 MiB, kept unchanged |

The formula is `size_limit()` in the code. The test
`SizeLimits.test_per_source_limits_are_largest_verified_plus_25_percent_in_whole_mib` pins every value. A source
with no recorded limit is refused (`stage_download`).

**Information still missing (CHIRPS).** No CHIRPS v3 file size was verified. This downloader's CHIRPS path never
completed: `rainfall/chirps-v3/monthly-africa/` in the data root is empty, and the CHIRPS data there came from a
mirror through `download_m3_environmental.py`. The 12 MiB limit rests on the raster dimensions, not on an observed
file. If a real file exceeds it, the download is refused with a clear message (it fails closed). The limit should be
confirmed once `data.chc.ucsb.edu` is reachable.

## 6. Regression tests (brief §7)

`dev/scripts/tests/test_download_m3_inputs.py` has 51 tests and uses the standard library only. **No external
service and no external DNS** is used. Network tests replace exactly three seams: `_RESOLVE` (the fake answers only
for names a test lists), `_dial` (it records the validated address the script asked for, then connects to a local
HTTP server on 127.0.0.1) and `_wrap_tls` (the identity). Everything between those seams is the production code. The
real `_wrap_tls`, compiled from the script's source, is checked separately: it calls `wrap_socket(…,
server_hostname=<host>)` on a CERT_REQUIRED + check_hostname context. No test certificate or key was created.

| Brief §7 requirement | Test(s) | Result |
|---|---|---|
| official HTTPS source allowed | `UrlPolicy.test_official_https_sources_are_allowed`, `DownloadFlow.test_official_https_download_is_preserved_end_to_end` | pass |
| file:// rejected; FTP / unsupported rejected; HTTP rejected | `UrlPolicy.test_non_https_schemes_are_refused`, `DownloadFlow.test_disallowed_url_is_never_contacted`, `PreFixBehaviour.test_file_url_*`, `…plain_http…` | pass |
| HTTPS→HTTP redirect rejected | `DownloadFlow.test_https_to_http_redirect_is_refused` | pass |
| unapproved / lookalike host rejected | `UrlPolicy.test_unapproved_and_lookalike_hosts_are_refused` (12 hosts + a Cyrillic homograph), `…paths_outside_the_approved_prefixes…` | pass |
| embedded credentials rejected | `UrlPolicy.test_embedded_credentials_are_refused_and_not_echoed` | pass |
| unexpected port rejected | `UrlPolicy.test_unexpected_ports_are_refused` (80, 8443, 444, 22, 0) | pass |
| IPv4 / IPv6 loopback and private rejected | `AddressPolicy.test_prohibited_addresses_are_refused` (27 addresses), `DownloadFlow.test_resolution_to_prohibited_addresses_is_refused_before_connecting` (12 answer sets, incl. mixed global + private), `UrlPolicy.test_ip_literals_are_refused` | pass |
| redirect to unapproved host rejected | `DownloadFlow.test_redirect_to_unapproved_host_is_refused_without_contact` (never resolved, never contacted, not retried) | pass |
| redirect to prohibited IP rejected | `DownloadFlow.test_redirect_to_ip_literal_or_file_is_refused`, `…redirect_to_approved_host_resolving_to_prohibited_address_is_refused` | pass |
| five valid redirects allowed; sixth rejected | `DownloadFlow.test_five_redirects_are_followed` (codes 301/302/303/307), `…test_sixth_redirect_is_refused` (6 requests; the 7th URL is never requested) | pass |
| invalid DNS rejected | `DownloadFlow.test_invalid_dns_is_refused` | pass |
| oversized rejected before writing beyond the limit | `SizeLimits.test_one_byte_over_the_limit_is_refused` (with and without Content-Length), `…oversized_stream_without_length_stops_at_the_limit` (5 MiB stream), `…declared_size_over_limit_is_refused_before_writing` (0 bytes written), `…resume_whose_total_exceeds_the_limit_is_refused`. A write spy on `.part` files proves the peak never exceeds the limit | pass |
| exactly-at-limit accepted | `SizeLimits.test_exactly_at_the_limit_is_accepted` (with and without Content-Length); `…metadata_limit_exact_and_plus_one` | pass |
| timeout / interruption fails safely | `TimeoutsAndInterruptions.test_read_inactivity_fails_safely_and_is_not_reported_complete` (ended by the 1 s read timeout, not the server), `…interrupted_transfer_is_not_reported_complete_and_resumes` (the `.part` keeps the 100 received bytes; the rerun sends `Range: bytes=100-` and completes), `…connect_timeout_is_10s_and_read_timeout_at_most_30s`, `…cli_rejects_timeouts_above_30s` | pass |
| valid official redirect allowed | `DownloadFlow.test_valid_official_redirect_is_followed` (github.com → media.githubusercontent.com) | pass |
| legitimate M3 download preserved | `DownloadFlow.test_official_https_download_is_preserved_end_to_end` (stage_download → validation → manifest SHA-256 and source URL), plus the live runs in §8 | pass |
| B110 behaviour; B311 disposition | `RetryDelay.*` | pass |
| no partial file reported complete | the stall, interruption and size tests (destination absent) | pass |
| no secret leakage in logs | `Diagnostics.test_credentials_and_query_values_never_reach_logs_or_errors` (captures DEBUG and above), `UrlPolicy.test_redaction_*` | pass |
| no unapproved destination contacted | `DownloadFlow.test_disallowed_url_is_never_contacted` (0 resolutions, 0 dials, 0 requests), `Diagnostics.test_chirps_listing_uses_only_links_inside_the_index_directory`, the redirect tests | pass |
| opener surface | `DownloadFlow.test_opener_has_no_http_file_ftp_data_or_proxy_handler`, `…test_no_direct_urlopen_remains`, `…test_tls_verification_is_never_disabled` | pass |

**Old behaviour fails, new passes.** The same test file was run against the d3539c2 script (`git show` copy, SHA-256
`28627762…c4edc8`) with `PE_DOWNLOADER_UNDER_TEST=<copy>`. Evidence: `evidence/tests/downloader-tests-against-d3539c2.txt`.
The run exits 1: **3 of 51 pass**. 4 of the 5 behavioural `PreFixBehaviour` tests FAIL:

- file:// fetched;
- plain HTTP to loopback contacted;
- `Retry-After` silently dropped;
- `--timeout 60` accepted.

The remaining tests error with `AttributeError`, because the control does not exist in the old script. The 3 that
pass check behaviour the old script already had: the jitter bounds, a parsable `Retry-After`, and file:// downloads
failing (by accident, §3 #5). Against the final script: **51 of 51 pass**, exit 0
(`evidence/tests/downloader-tests-final.txt`).

## 7. Gates: commands, exit codes, results (fresh runs on the final tree)

| Command | Started (UTC) | Exit | Result |
|---|---|---|---|
| `ci/security.sh sast` | 2026-11-30 11:49:58 | **0** | `sast-bandit`: 198 findings now, 199 in the baseline, **0 pairs worse**, 1 better (`InSAR-Final-main/backend/scripts/join_insar.py` B608, pre-existing; the baseline was not tightened or rewritten). `sast-nosec-audit`: 335 suppressed findings in 114 pairs, **335 recorded, 0 comments without a reason, 0 problems**. `sast-ruff`: 0 findings, 0 in the baseline |
| `ci/security.sh secrets` | 11:57:28 (final; also 11:50:53 on the code, exit 0) | **0** | secrets-history pass, secrets-working-tree pass. A re-run after this report was first written exited **1**: one generic-api-key match in this report, where it quoted the downloader's allowlisted argument text (an allowlist bound to the downloader file only). The sentence was reworded; no allowlist or ignore entry was added. The content-bound allowlist for the downloader's `record_file()` argument list (`.gitleaks.toml`, second entry) still matches: that line's text is unchanged |
| `/usr/bin/python3 -X faulthandler -m unittest discover -v -s dev/scripts/tests -p test_download_m3_inputs.py` (the new CI step's command) | 11:51:00 | **0** | 51 tests, OK |
| `python3 -m unittest discover -s ci/tests` | 11:51:18 | **0** | 50 tests, OK |
| `env PYTHONPATH=dev /usr/bin/python3 -X faulthandler -m unittest discover -v -s dev/m3qa/tests -t dev` (the CI `m3qa-unittest` command) | 11:51:31 | **0** | **58 tests, OK** (floor ≥ 58 met) |
| bandit 1.9.4 on the downloader: the d3539c2 copy, then the final file | 11:56:33 | — | 5 → 0 (`--ignore-nosec`: 1, B311 at :379) |
| `sha256sum ci/baselines/bandit.json`; `git diff --quiet ci/baselines` | 11:53 | 0 | `2edbd94c595e2e34600d94472f0363eb8b2f728b6c2380ee9a796a6b6986d37b`, the same as at start; `ci/baselines/` unchanged (test floors included) |

Tool versions: bandit 1.9.4, ruff 0.17.4, Python 3.10.12 (system; downloader, M3 QA, tests). Logs:
`evidence/gates/*.txt`, each ending in `exit=<code>`.

**Before (historical, not re-run).** The previous closure (`ws1-final-security-closure-report.md` §15) recorded
`sast-bandit` exit 1: 203 findings, 199 recorded, 3 pairs above the baseline, all in this file. That matches
today's measured 5 findings in the d3539c2 copy plus today's 198 findings elsewhere. The SAST gate was not re-run on
the d3539c2 tree, because that would have needed a second checkout or a reset, both prohibited.

## 8. Live verification against the official hosts

These checks are evidence, not tests: the tests never contact external services.

- `download_m3_inputs.py --dry-run --skip-chirps --data-root <scratch>` exits 0. All three sources are planned:
  640.5 MiB known, 0 unknown, and no refusal (`evidence/live/dry-run.txt`). **The first such run found a regression in
  my own allowlist**: the API's current link (`/data/snapshots/…`) was refused. It was corrected with the evidence
  in §5, and the limit rose from 7 to 8 MiB.
- The geoBoundaries ZIP was downloaded through `stage_download` into empty scratch directories by both routes
  (`evidence/live/geoboundaries-download.txt`). The current link gives 6,029,757 B, a valid ZIP. The release link
  (github 302 → media) gives 5,728,988 B, **with a SHA-256 equal to the acquired file's**.
- A dry run with CHIRPS for 2024 exits 0 (`evidence/live/dry-run-with-chirps.txt`). The index connect attempts time
  out at **10.04 s** each, then discovery is reported "blocked" and the other datasets stay planned. No file is
  substituted.

The HydroBASINS and HydroRIVERS archives (≈ 634 MiB together) were not re-downloaded. HEAD sizes were taken through
the hardened path (dry run) and equal the manifest.

## 9. Comparison with Trajectory B's historical evidence

| Item | B (historical, `ws1-final-security-closure-report.md`) | This task (fresh) |
|---|---|---|
| The five downloader findings | not closed; OD-18 (edit refused); proposed patch: an http/https scheme check + 5 annotations | 4 fixed in code + 1 reviewed suppression. B's patch would have allowed plain HTTP, any host, any address and any size. It is superseded, not applied |
| `sast-bandit` | exit 1 (203 / 199, 3 pairs) | exit 0 (198 / 199, 0 pairs worse) |
| nosec audit / Ruff | 0 / 0 | 0 problems (335 recorded) / 0 |
| M3 QA | 58 passing | 58 passing |
| Pillow 13.0.0 / Python 3.12 (Weespas) | B's remediation | untouched: no Weespas file changed, and Trajectory A's libvips strategy was not used. B's Weespas, Twin and dependency results are cited as **historical** and were not re-run, because nothing in this change can affect them (only the stand-alone downloader, its tests, a CI step and two JSON records changed) |

## 10. Behaviour changes an operator will notice

- `--timeout` now defaults to **30 s** (was 60) and accepts 5–30. `--metadata-timeout` accepts 3–30. A connection
  attempt gives up after 10 s.
- Proxies from the environment are **no longer used**. On a network that requires a proxy, the downloader would
  need an explicit, reviewed proxy design that still applies the destination checks.
- A geoBoundaries link that leaves the approved hosts or prefixes is refused and reported as a failed item; the
  other datasets continue. The same applies to an artifact over its limit: the message names the limit and the
  source.
- A refused or over-limit transfer is not retried and leaves no `.part` file. An interrupted transfer still keeps
  its `.part` and resumes.

## 11. Remaining risks (disclosed)

1. **DNS rebinding (residual, reduced).** The name is resolved once per connection and the connection goes to that
   validated address, so a check-then-reconnect rebinding is closed. What remains: an approved host's own DNS can
   point at any *globally routable* address, and TLS certificate verification is then what binds identity. A
   compromised approved provider is outside what a client-side allowlist can stop.
2. **CHIRPS limit is derived, not observed** (§5). It fails closed if wrong.
3. **Path-prefix breadth.** `www.geoboundaries.org/data/snapshots/` and `github.com/wmgeolab/geoBoundaries/` cover the
   whole release tree of the provider's repository, not only Kenya ADM1. Every artifact is still bounded at 8 MiB
   and validated as a ZIP.
4. **The read timeout is an inactivity timeout.** A server that trickles bytes slowly but steadily can keep a
   transfer alive. The per-source byte limit bounds what it can deliver.
5. **Not exercised against a real TLS handshake in tests** (identity seam, by design: no key is created). The live
   runs in §8 used real TLS to the real hosts.
6. **Housekeeping.** An `HTTPError` response is closed by the garbage collector rather than explicitly (a
   `ResourceWarning`; the old code did the same). `.gitleaks.toml` and `.gitleaksignore` still describe the file as
   "must stay byte-identical (owner instruction)". That text is superseded by this task's authorisation, but those
   files are out of this task's scope, and the allowlist itself still matches (the secret scan passes). Both are
   recorded as follow-ups.

## 12. Owner decisions and external blockers (recorded, not decided)

- **OD-18 is resolved by this task's brief**, which authorises modifying `download_m3_inputs.py` for this remediation.
  An update is appended to the owner-decision register. No other register entry was changed.
- **Still the owner's:**
  - OD-12 / D-5 / D-6: database access to restricted dwelling records. No grant was changed.
  - OD-19: the deployed Weespas runtime on Python 3.12. The deployment was not inspected.
  - OD-9: the 82 inherited dependency advisories. Their status was not changed.
  - D-2 / D-3 / OD-4 / OD-8: accuracy targets.
  - D-11 / OD-7: performance targets.
  - OD-1 / OD-2 / OD-14: production exposure and gateway rate limits.
  - OD-3: reviewer grants.
  - OD-6 / OD-16: second-person rule.
  - OD-13 / OD-15: the token contract.
  - D-4: licensing.
  - OD-10 / OD-17: acknowledgement of the scanner exceptions and suppression dispositions. This task adds one
    suppression (B311 above).
- **External blockers:**
  - **Hosted CI.** Re-checked at 11:53 UTC: the newest run is still 2026-11-29 10:45 (scheduled, remote `main` at
    `5bff617`, failure; the previous report recorded the account lock for billing). Local `main` is 11 commits
    ahead and unpushed. **No hosted result exists for this work; local CI is not hosted CI.**
  - **Development JWT keys** are absent from `dev/keys/` (0 PEM). None was generated, copied or rotated.
  - **`data.chc.ucsb.edu`** was unreachable from this host.

## 13. Tests not run, and why

- **Twin pytest suite (571), Weespas, Weespas-PostgreSQL, Commerce, InSAR backend, Mobility, browser suites: not
  re-run.** No file they import or execute changed. The only CI script change is a new step in the Twin job, and its
  exact command was run (§7). B's results for them remain **historical**. Mobility and the browser suites also
  require the absent development keys.
- **`ci/test-backend.sh twin` as a whole: not run.** It would re-run the unchanged Twin pytest suite on PostgreSQL;
  the two unittest steps inside it (M3 QA, the new downloader step) were run with their exact commands.
- **`ci/security.sh deps | config | workflows`: not re-run.** No lockfile, configuration or workflow changed.
- **`dev/scripts/tests/test_download_m3_environmental.py`: not run.** It tests a different script, which was not
  changed.
- **Full HydroBASINS / HydroRIVERS re-download: not done.** The sizes were verified by HEAD through the hardened
  path, and the data root already holds the verified files.

## 14. Evidence manifest

Directory: `.ci-work/m5-2/ws1-final-security-closure/m5-2-ws1-bandit-closure-d3539c2/evidence/`. The SHA-256 of
every evidence file, this report, the changed files and the two updated documents is listed in
`evidence/MANIFEST.sha256`. It was verified with `sha256sum -c MANIFEST.sha256` (all OK; the result is stored in
`evidence/MANIFEST.verify.txt`).

| File | Content |
|---|---|
| `00-startup.txt` | start-up verification (HEAD, clean tree, baseline hash, keys count, versions) |
| `sources/redirect-chains.txt` | redirect chains, sizes and the live geoBoundaries API answer |
| `tests/downloader-tests-final.txt` | 51 / 51 pass (exit 0) |
| `tests/downloader-tests-against-d3539c2.txt` | the same tests against the original script (exit 1) |
| `gates/security-sast.txt`, `gates/security-secrets.txt`, `gates/ci-tests.txt`, `gates/m3qa.txt` | the fresh gate runs |
| `gates/bandit-before-after.txt` | per-file Bandit before / after, baseline hash |
| `live/dry-run.txt`, `live/dry-run-with-chirps.txt`, `live/geoboundaries-download.txt` | live checks against the official hosts |

## 15. Handoff

- **Outcome:** `M5.2 WS1 TECHNICAL CLOSURE COMPLETE — OWNER DECISIONS RECORDED`.
- **HEAD:** start `d3539c21ad256f27e3a2c01a98c258eee50f6cb6`, final `d3539c21ad256f27e3a2c01a98c258eee50f6cb6` (uncommitted
  changes).
- **Path / branch:** `/home/christinendungu/src/PE`, `main`.
- **Final tree:**
  - modified (unstaged): `ci/security/bandit-closure-ledger.json`, `ci/security/nosec-inventory.json`,
    `ci/test-backend.sh`, `dev/scripts/download_m3_inputs.py`,
    `docs/insar-city-digital-twin/m5-2/owner-decision-register.md`,
    `docs/insar-city-digital-twin/m5-2/ws1-final-security-closure-report.md`;
  - new (untracked): `dev/scripts/tests/test_download_m3_inputs.py`, this report.
- **Results:** Bandit gate exit 0 (198 / 199, 0 worse); nosec audit exit 0 (335 / 335, 0 problems); Ruff exit 0
  (0); secrets exit 0; M3 QA 58 OK; downloader 51 OK; `ci/tests` 50 OK.
- **No weakening:** the Bandit, Ruff and test-floor baselines are unchanged (`ci/baselines/` git diff empty; Bandit
  SHA-256 `2edbd94c…6d37b`); no rule disabled, no exclusion added, no assertion removed.
- **Evidence / report:** `.ci-work/m5-2/ws1-final-security-closure/m5-2-ws1-bandit-closure-d3539c2/evidence/` and
  `docs/insar-city-digital-twin/m5-2/ws1-bandit-closure-report.md`.
- **Owner decisions / blockers:** §12.
- **Start-up verification for the next session:**

```bash
cd /home/christinendungu/src/PE
git rev-parse --abbrev-ref HEAD                      # main
git rev-parse HEAD                                   # d3539c21ad256f27e3a2c01a98c258eee50f6cb6 (unless the owner committed)
git status --porcelain=v1                            # the 6 modified + 2 untracked files above
sha256sum ci/baselines/bandit.json                   # 2edbd94c595e2e34600d94472f0363eb8b2f728b6c2380ee9a796a6b6986d37b
sha256sum dev/scripts/download_m3_inputs.py          # 3219ec146a8ad5227f0437507169290d5f503f0134aefc543694c9a630d7afd6
(cd .ci-work/m5-2/ws1-final-security-closure/m5-2-ws1-bandit-closure-d3539c2/evidence && sha256sum -c --quiet MANIFEST.sha256)
ci/security.sh sast                                  # exit 0
/usr/bin/python3 -m unittest discover -s dev/scripts/tests -p test_download_m3_inputs.py   # 51 OK
env PYTHONPATH=dev /usr/bin/python3 -m unittest discover -s dev/m3qa/tests -t dev          # 58 OK
```

---

## 16. Acceptance-verification addendum (2026-11-30, 12:24–12:45 UTC; starting commit `0524a6b`)

**Outcome of the acceptance verification: `M5.2 WS1 NOT COMPLETE`.** One required criterion is not met: **the CHIRPS
size limit is not derived from a measured legitimate artifact** (§16.2). The official data server is still
unreachable from this host, and no authoritative measurement exists elsewhere. Every other criterion was verified
with fresh runs. Sections 1–15 above are the historical record of the implementation task and are not rewritten;
where this addendum corrects one of them, it says so.

Evidence: `.ci-work/m5-2/ws1-final-security-closure/m5-2-ws1-acceptance-0524a6b/evidence/`, with its own SHA-256
manifest (`MANIFEST.sha256`, verified). The implementation task's evidence directory was not modified.

### 16.1 Identity

| | |
|---|---|
| Workspace / branch | `/home/christinendungu/src/PE`, `main`, the only worktree, 0 stash entries |
| Starting HEAD | `0524a6b7798f979380bacbe7ee6e080910fa57f5` ("security(m5.2): close downloader Bandit findings", parent `d3539c2`), clean tree, object readable |
| Committed files vs the implementation task's manifest | all 9 repository files listed in the previous `MANIFEST.sha256` are byte-identical in `0524a6b` (`evidence/00-startup.txt`) |
| Final HEAD | `0524a6b7798f979380bacbe7ee6e080910fa57f5`: unchanged, nothing staged, committed or pushed |

### 16.2 CHIRPS size limit — NOT VERIFIED (criterion not met)

- **Downloader.** The index is `https://data.chc.ucsb.edu/products/CHIRPS/v3.0/monthly/africa/tifs/`. File URLs
  are links directly inside that directory named `chirps-v3.0.YYYY.MM.tif`, on host `data.chc.ucsb.edu`
  (128.111.100.31) under allowlist prefix `/products/CHIRPS/v3.0/`.
- **Configured limit.** 12 MiB = **12,582,912 bytes**: 9,600,000 × 1.25 = 12,000,000 B = 11.44 MiB, rounded up to
  12 MiB. The 9,600,000 is the raster size of a 1500 × 1600 float32 grid. It is **an estimate, not a measured
  artifact**.
- **Attempts in this session:**
  - HTTPS HEAD of the index and README: connect timeout at 20 s.
  - TCP 443 and TCP 80: timed out at 20 s.
  - `ftp.chc.ucsb.edu:21` and rsync `:873`: timed out.
  - Only `www.chc.ucsb.edu:443` (the website, not the data server) connects.
  - The hardened downloader itself: connect timeout at 10.00 s.
  - Earlier attempts are listed in §5. Web search finds no published per-file size.
- **Local and repository evidence examined; none establishes the size:**
  - Both legacy Africa directories in the data root are empty.
  - The 1,100 CHIRPS files in the acquisition manifest are ~35–37 KB *windowed extracts* of the *global* COGs,
    read by HTTP range requests from a third-party mirror. The mirror's published source size (e.g. 30,142,896 B for
    1981.01) belongs to a different product, and its SHA-256 was not verified locally.
  - The downloader comment "~4.5–5.8 MiB" (commit 5bff617) is unsourced.
- **What is tested at the real configured value.** New test
  `SizeLimits.test_chirps_limit_exact_and_plus_one_through_stage_download` runs through `stage_download`, with and
  without Content-Length: 12,582,912 B accepted, 12,582,913 B refused, and the peak bytes written equal the limit.
  The streaming enforcement is unchanged and verified (§4 F).
- **Risk.**
  - A legitimate file above 12,582,912 B would be **refused** (fail closed, with a named limit). That needs about
    2.98 MB of TIFF structure beyond the raw raster, which the documented plain LZW GeoTIFF does not suggest, but
    internal overviews (~+33 %) would exceed it.
  - In the other direction, at most 12 MiB of unexpected content per file is written before refusal.
- **To close.** When `data.chc.ucsb.edu` is reachable:
  1. HEAD all 550 monthly files and take the largest Content-Length, plus a full GET and TIFF check of that file.
  2. Set `VERIFIED_SIZES["chirps_v3_monthly_africa"]`.
  3. Update the pinned value in `test_per_source_limits_are_largest_verified_plus_25_percent_in_whole_mib`.
- Evidence: `evidence/chirps/01-reachability.txt`, `02-other-endpoints.txt`, `03-summary.txt`.

### 16.3 Environment proxies — evidence-backed, no weakening; the operational question is recorded (OD-20)

**What the original downloader did.** At `d55b59e` (byte-identical at `d3539c2`) the downloader called
`urllib.request.urlopen`. Its default opener contains a `ProxyHandler` that reads the environment. Measured with a
local recording proxy and synthetic credentials (`evidence/proxy/01-d55b59e-proxy-behaviour.txt`; nothing left the
host, and an external-lookup guard blocked any direct attempt):

| Case | Original behaviour |
|---|---|
| `HTTPS_PROXY` / `https_proxy`, https URL (`fetch_bytes`, `head_size`) | `CONNECT data.hydrosheds.org:443` sent to the proxy, **with Proxy-Authorization** |
| `HTTP_PROXY`, http URL | absolute-URI `GET http://data.hydrosheds.org/…` sent to the proxy |
| `HTTP_PROXY` + `NO_PROXY=127.0.0.1` | proxy bypassed, origin contacted directly |

The support was **implicit and undocumented**: no parameter, comment or document of the downloader mentions proxies.

**What the current downloader does.** It never uses a proxy. `build_opener()` installs no `ProxyHandler`, and
`_PolicyHTTPSConnection` connects only to the validated address of an approved host.

**Does any checked-in configuration depend on proxies?** **No.** `git grep` finds no `HTTP(S)_PROXY` / `NO_PROXY` /
`ALL_PROXY` in workflows, CI scripts, deployment templates, env examples, Dockerfiles or documentation. The only
occurrences are the two downloader test files, which clear them. Every "proxy" in configuration is the *inbound*
reverse-proxy setting `TRUSTED_PROXY_HOPS` of the web services, which is unrelated. No proxy variable is set on
this host, and the recorded real acquisitions ran without one.

**Decision rule applied (brief §4):** no project configuration depends on environment proxies. The current policy is
therefore documented and tested, and proxy support was **not** re-enabled.

**Threat model, for the owner.** A proxy moves name resolution and the outbound connection to the proxy.
- With an HTTPS `CONNECT` tunnel, the client could still enforce the scheme, port and exact host allowlist,
  validate every redirect, and verify TLS end to end against the host name (the proxy sees only the host and port).
- The client **cannot** enforce the resolved-address (SSRF) checks: it never learns the address the proxy connects
  to. Restoring proxy support therefore means **trusting the proxy** to refuse loopback, private, link-local and
  metadata addresses. That is a change of the security model, which is the owner's decision.

Recorded as **OD-20** in the owner-decision register. It is not blocking: no configured environment needs it.

**Tests (new, `EnvironmentProxy`, local recording proxy).** The opener is rebuilt inside the proxy environment for
each test.

| Brief requirement | Test | Result |
|---|---|---|
| valid configured HTTPS proxy | `test_configured_https_proxy_is_not_used_the_destination_is_reached_directly` (download succeeds direct to the validated address; proxy receives nothing) and `test_opener_built_in_a_proxy_environment_has_no_proxy_handler` | pass |
| malformed proxy configuration | `test_malformed_proxy_configuration_does_not_change_the_connection` (5 values) | pass |
| `NO_PROXY` for a permitted destination | `test_no_proxy_for_a_permitted_destination_gives_the_same_direct_connection` (4 values) | pass |
| prohibited destination | `test_prohibited_destinations_are_refused_and_nothing_reaches_the_proxy` (foreign host, http, port 8443, IP literal, approved name resolving to 10.0.0.7) | pass |
| TLS validation stays enabled | `test_tls_verification_stays_enabled_in_a_proxy_environment` | pass |
| no credential leakage to the proxy, the logs or the server | `test_credentials_reach_neither_the_proxy_nor_the_logs_nor_the_server` (URL credentials, proxy credentials; no Authorization / Proxy-Authorization header reaches the server) | pass |
| unsafe redirect cannot bypass the policy through the proxy | `test_unsafe_redirect_cannot_use_the_proxy_to_bypass_the_policy` (http, foreign host, 169.254.169.254) | pass |
| original behaviour | `PreFixBehaviour.test_environment_proxy_is_not_contacted` | **FAILS on d55b59e** (the proxy received `CONNECT data.hydrosheds.org:443`), passes now |

Two fixture defects were found and corrected during this work. Both failed runs are kept as labelled records in
`evidence/proxy/00-…` and `00b-…`.
- **First run.** Blank lower-case `*_proxy` values cancelled the upper-case ones, so two cases went **directly to
  the public `data.hydrosheds.org`** and received HTTP 404 for a nonexistent path. Nothing was downloaded. The
  corrected script removes unset variables and blocks every non-loopback lookup.
- **Second run.** urllib caches its default opener and its proxy settings per process, which invalidated the HTTP
  rows. The corrected script resets the opener per case.

### 16.4 Timeouts — verified; one help-text inaccuracy corrected

How each value is enforced (`_PolicyHTTPSConnection.connect`, `effective_read_timeout`):

| Requirement | Implementation | Verified by |
|---|---|---|
| CLI default 30 s | `--timeout` default `MAX_READ_TIMEOUT_S` = 30; `--metadata-timeout` default 15 | `TimeoutValidation.test_defaults_are_30s_and_15s` |
| CLI maximum 30 s | `not 5 <= timeout <= 30` and `not 3 <= metadata_timeout <= 30` → `parser.error` (exit 2) | `…test_boundaries_are_accepted` (5, 30, 3, 30) |
| negative / zero / below minimum / above maximum / non-integer rejected | the same check, plus argparse `type=int` | `…test_negative_zero_small_large_and_non_numeric_values_are_rejected` (−1, 0, 4, 31, `abc`, `10.5`; metadata −5, 0, 2, 31: all exit 2) |
| connection timeout ≤ 10 s | `socket.create_connection(address, timeout=min(10, read timeout))`, **per validated address** (a name with two addresses can take 2 × 10 s per attempt) | `…test_connect_timeout_is_min_of_10s_and_the_read_timeout` (30→10, 15→10, 5→5, 3→3); `…test_connect_timeout_fails_safely_with_a_useful_redacted_diagnostic`; **live**: 10.00 s (`--timeout 30`) and 5.00 s (`--timeout 5`) against the unreachable CHC host (`evidence/timeouts/01-live-connect-timeout.txt`) |
| read inactivity timeout ≤ 30 s | `sock.settimeout(read timeout)` **before** the TLS handshake. It bounds the handshake and every individual read, not the total transfer duration | `…test_connect_timeout_is_min_of_10s_and_the_read_timeout` (socket timeout 30/15/5/3); `TimeoutsAndInterruptions.test_read_inactivity_fails_safely_and_is_not_reported_complete` |
| diagnostics without credential leakage | the failure message names "timed out" and the redacted URL; no `.part` file is created when the connection fails | `…test_connect_timeout_fails_safely_with_a_useful_redacted_diagnostic` |

**Correction.** The help text said "connections time out after 10s", which is wrong for `--timeout` values below 10.
For example, with `--timeout 5` the connect limit is 5 s. The two help strings now say "each connection attempt
times out after 10s or this value, whichever is shorter" (`dev/scripts/download_m3_inputs.py:879`, `:881`; help
text only, no behaviour change). A test pins the wording (`…test_help_states_the_implemented_rule`). The §4 E row
above ("Connect: `CONNECT_TIMEOUT_S = 10`, per validated address") is completed by this: the connect limit is
`min(10 s, read timeout)`, and the TLS handshake falls under the read timeout.

Not changed, noted only: the retry warning prints "retry 1/1 in N s" on the last attempt, where no wait follows. That
wording comes from the original code and is cosmetic.

### 16.5 Bandit reconciliation, baseline and inventory — verified

Source: `evidence/gates/02-ledger-reconciliation.txt` and `03-baseline-and-exclusions.txt`, against this session's
`ci/security.sh sast` scan files (copied into `evidence/gates/`).

- **Five ledger rows, one per original finding:**
  - B110 at d3539c2 line 111 (`except Exception:`): fixed.
  - B311 at line 113 (`random.uniform`): verified false positive.
  - B310 at lines 121, 149 and 296 (each `urllib.request.urlopen`): fixed.
- **Each row is complete.** Every row has all of: what, root cause, input path, exploitability, change, evidence,
  test and result.
- **The cited evidence exists.** Every cited test exists. Every evidence line range contains its fix
  (`except (TypeError, ValueError, OverflowError, IndexError)`, `nosec B311`, `open_url(`).
- **Fixed means fixed, not moved.**
  - The final file has 0 `urllib.request.urlopen` calls and no `except Exception: pass`.
  - It has exactly one `random.` use, at line 379.
  - A finding is not counted as resolved merely because its line number moved.
- **Scan results match the ledger.**
  - Fresh scan: **0 findings** in the file. `--ignore-nosec`: 1 finding (B311 at 379), equal to the inventory's
    single entry (B311, count 1, `REVIEWED:`).
  - The ledger's `counts` equal a recount, and no `owner_decision` row remains.
- **Baselines unchanged.**
  - `ci/baselines/bandit.json` SHA-256 is `2edbd94c…6d37b`, unchanged.
  - The Bandit task (`0524a6b`) and this verification changed nothing in `ci/baselines/`, `ci/security.sh`,
    `ci/scripts/nosec_gate.py`, `ci/scripts/ratchet.py`, or any bandit configuration file (`git diff d3539c2` is
    empty).
  - The only differences since `d55b59e` are Trajectory B's checkpoint `d3539c2`, and both strengthen the gates: the
    twin test floor was **raised** from 551 to 571, and a step was renamed.
- **No blanket exclusions.** The bandit `-x` list is unchanged
  (`*/.venv/*,*/node_modules/*,*/tests/*,*/e2e/*`).
- **Audit.** The nosec audit reports 335 suppressions recorded, 0 without a reason, and 0 problems.

### 16.6 CI integration — verified locally (hosted CI not available)

**Invocation chain:**
1. `.github/workflows/ci.yml` (on pull requests, on push to `main`, and on manual dispatch) calls
   `./.github/workflows/_pipeline.yml`, as do `release.yml` and `extended.yml`.
2. `_pipeline.yml` job `twin` has no `if:`, so it runs in every tier. It runs `ci/test-backend.sh twin`.
3. In case `twin`, after `m3qa-unittest`, the script runs
   `pe_step m3-downloader-unittest /usr/bin/python3 -X faulthandler -m unittest discover -v -s "$PE_REPO_ROOT/dev/scripts/tests" -p test_download_m3_inputs.py`.
4. `pe_step` records a failure, and `pe_finish` fails the job.

**Demonstration.** The real `ci/test-backend.sh twin -k test_twin_api_rate_limit_atomicity` was run locally
(`evidence/ci/01-test-backend-twin-filtered.txt`, exit 0, 161 s). The pytest step was filtered to one
database-free module (16 tests) to keep the run bounded, so the twin test floor was not checked; the script itself
says so. The unittest steps take no filter:
- `m3qa-unittest`: 58 OK;
- **`m3-downloader-unittest`: 67 OK**.

**Not available.** No hosted CI result exists: the account billing lock recorded earlier is unchanged, and
`0524a6b` is not pushed.

### 16.7 Evidence manifest of the implementation task — verified

`.ci-work/m5-2/ws1-final-security-closure/m5-2-ws1-bandit-closure-d3539c2/evidence/MANIFEST.sha256`: `sha256sum -c`
gives **22 / 22 OK**, exit 0 (`evidence/01-previous-manifest-verify.txt`). Composition: 13 evidence files and 9
repository files, the latter at their `0524a6b` content. The §14 text above calls them "every evidence file … and
the changed files"; the "22 evidence files" in the acceptance brief counts both kinds. No file in that directory is
unlisted, and nothing in it was changed.

Note for later sessions: the files that changed in this verification (the downloader, the test file, and the three
documents) now differ from their entries in that historical manifest. They are recorded with their new hashes in
the acceptance manifest; the historical manifest was deliberately not regenerated.

### 16.8 Owner-decision identifiers — reconciled

| Identifier | What it is (canonical source) | State |
|---|---|---|
| **OD-12** | owner decision: dwelling-level privacy controls (register §OD-12; related to D-5 / D-6 in `m5-1/owner-decisions.md`) | open |
| **D13** | **not an owner decision.** It is deliverable 13 of the final-security-closure acceptance matrix (`ws1-final-security-closure-report.md` §19: "database access matrix and all unresolved owner decisions recorded", PASS for reporting), which points to the OD-12 packet. Unrelated: defect `D13` in `01-current-state-audit.md` | not interchangeable with OD-12; §12 above correctly cites OD-12 / D-5 / D-6 |
| **OD-18** | change to the downloader | resolved by the implementation brief (register update) |
| **OD-19** | the deployed Weespas runtime on Python 3.12 | open; the deployment was not inspected |
| **OD-9** | the inherited dependency advisories | open; no status was changed |
| **OD-20 (new)** | environment-proxy support for the M3 downloader (§16.3) | open, not blocking |

### 16.9 Fresh gate results (final tree, this session)

| Command | Start (UTC) | Exit | Tests | Result | Log (`evidence/…`) |
|---|---|---|---|---|---|
| `ci/security.sh sast` | 12:37 | **0** | — | bandit 198 vs 199 baseline, 0 pairs worse; nosec 335 / 335, 0 problems; ruff 0 | `gates/01-security-sast.txt` |
| `/usr/bin/python3 -m unittest discover -v -s dev/scripts/tests -p test_download_m3_inputs.py` | 12:39 | **0** | 67 | 67 passed, 0 failed, 0 errors, 0 skipped | `gates/04-downloader-tests.txt` |
| `env PYTHONPATH=dev /usr/bin/python3 -m unittest discover -v -s dev/m3qa/tests -t dev` | 12:40 | **0** | 58 | 58 passed, 0 failed, 0 errors, 0 skipped | `gates/05-m3qa.txt` |
| `python3 -m unittest discover -s ci/tests` | 12:41 | **0** | 50 | 50 passed | `gates/06-ci-tests.txt` |
| `ci/test-backend.sh twin -k test_twin_api_rate_limit_atomicity` (bounded) | 12:34 | **0** | 58 + 67 + 16 | all steps passed | `ci/01-test-backend-twin-filtered.txt` |
| same downloader suite against the `d55b59e` script | 12:41 | 1 | 67 | 3 pass, 5 fail, 49 error (absent controls) — the expected direction | `gates/07-downloader-tests-against-d55b59e.txt` |
| `ci/security.sh secrets` | 12:44 (after this addendum was written) | **0** | — | secrets-history pass, secrets-working-tree pass (0 findings) | `gates/08-security-secrets.txt` |

Exact start and end times are in each log's first and last lines. The downloader suite grew from 51 to 67 tests:
6 `TimeoutValidation`, 8 `EnvironmentProxy`, 1 CHIRPS boundary test, and 1 `PreFixBehaviour` proxy test. No test
or assertion was removed.

Not re-run (no dependency on the downloader): the full Twin PostgreSQL suite, Weespas, Commerce, InSAR, Mobility,
and the browser suites. Mobility and the browser suites also need the absent development key pair. Their earlier
results remain historical.

### 16.10 Changed files in this verification (uncommitted)

| File | Change | Why it was necessary |
|---|---|---|
| `dev/scripts/download_m3_inputs.py` | +2 / −2: two `--help` strings | the help text misstated the connect timeout (§16.4). No behaviour change |
| `dev/scripts/tests/test_download_m3_inputs.py` | +253 / −0: 16 tests and a local recording-proxy fixture | the acceptance criteria require proxy, CLI-bound, connect-timeout and CHIRPS-limit tests that did not exist |
| this report | §16 appended | acceptance record |
| `ws1-final-security-closure-report.md` | dated pointer at the top | so that the historical report points to this outcome |
| `owner-decision-register.md` | update section: OD-20 added, identifier note | proxy decision; OD-12 / D13 reconciliation |

### 16.11 Remaining owner decisions and external blockers

- **Engineering criterion not met:** the CHIRPS size limit is still estimated. The external blocker is that
  `data.chc.ucsb.edu` is unreachable from this host.
- **Owner decisions:**
  - OD-20 (new): proxy support.
  - OD-12: dwelling privacy.
  - OD-19: the Weespas production runtime.
  - OD-9: inherited advisories.
  - OD-1 / OD-2 / OD-14: exposure and shared limits.
  - OD-3, OD-4 / OD-8, OD-6 / OD-16, OD-7, OD-13 / OD-15, D-4.
  - OD-10 / OD-17: acknowledgement.
  - None was decided here.
- **External:**
  - **Hosted CI:** blocked by billing, not run, and not claimed.
  - **Development JWT keys:** absent; none was generated.
