# Changelog

## 1.0.7

- Compare recorded benchmark configurations side by side and identify identical sessions.

## 1.0.6

- Require a positive integer when `/api/ps` reports a non-null `context_length` after generation.
- Preserve existing results on invalid context lengths, even with `--overwrite`.

## 1.0.5

- Preserve generated text verbatim, including leading and trailing whitespace.
- Accept zero or omitted prompt counts. Reject malformed prompt counts and report numeric overflow without a traceback.
- Check reported generation models against the selected tag and local aliases with the same digest. Failed checks preserve existing results even with `--overwrite`.

## 1.0.4

- Show the local endpoint and how to retry when preflight or a benchmark cannot reach Ollama.
- Link to a saved session for offline review.

## 1.0.3

- Add `--preflight` to check the local Ollama version and installed model metadata without generating text or writing a result.
- Show how to check the selected model before a first run.

## 1.0.2

- Require a nonblank installed model digest before generation.
- Match reported loaded digests for residency and final allocation, with tag fallback when digest metadata is omitted. Preserve earlier output on a final identity mismatch.
- Clarify that the first-result example makes three generation requests plus metadata reads.

## 1.0.1

- Benchmark requests now stay at the selected loopback endpoint: proxy handling is disabled and HTTP redirects are rejected.
- Synthetic GET and POST redirect regressions cover the local connection boundary without requiring Ollama or a GPU.
- Earlier result files and the v1.0.0 release remain unchanged.

## 1.0.0

- The default endpoint matches Ollama's desktop port 11434; context length is explicit and recorded with the request settings.
- Existing result files are preserved by default. Explicit overwrite replaces a result only after the complete measurement succeeds.
- Invalid runtime metadata, unavailable endpoints/models and interrupted measurements fail clearly without a successful result.
- Models reported as remote/cloud are rejected before generation, preserving the local measurement scope.
- Versioned source ZIPs, checksums, developer instructions and fresh consumer checks provide a reproducible starting point.
- Earlier measurement files remain unchanged. The new short real run retains every first response and does not make a general speed or quality claim.
