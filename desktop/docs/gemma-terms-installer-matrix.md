# Gemma terms — installer / acceptance test matrix

Manual checks for Dhara Desktop builds that include EmbeddingGemma.

| Scenario | Expected |
|----------|----------|
| Assisted NSIS install (license page shown) | HKCU `Software\Dhara\GemmaTermsHash` written; first launch **no** terms dialog if marker matches current hash |
| Silent install (`/S`) | No marker written; first launch shows in-app dialog when embeddings bundled |
| Assisted upgrade with **new** terms hash | Marker/old accept stale → dialog on launch |
| Decline in dialog | Banner in shell; keyword-only NCO (`Gemma terms not accepted`); no re-prompt until hash changes |
| Accept in Settings → Licenses after decline | Semantic NCO on next Suggest NCO (no worker restart) |
| Ollama pull before accept | Refused with message to accept terms |
| `-SkipEmbeddings` build | No `GEMMA_TERMS_HASH` define; no EmbeddingGemma dialog; Ollama pull still gated on accept if license files present |
| Built installer license page | Shows Apache + Gemma Terms + Prohibited Use (incl. curly quotes if present) |

## Build prerequisites

```powershell
# From desktop/
powershell -File scripts\build-installer-license.ps1
node scripts\test-gemma-terms-hash.mjs
powershell -File scripts\build-installer.ps1
```

Changing only the `RETRIEVED:` date in license sources must not change `GEMMA_TERMS_HASH`.
