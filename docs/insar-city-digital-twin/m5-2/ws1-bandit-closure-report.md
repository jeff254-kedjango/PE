# M5.2 WS1 — Final Security Hardening, Bandit Closure and Milestone Completion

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
