# Threat model

Scope: one motor rig, one Windows computer running backend and web app, operators on that computer or a trusted local network. Not designed for the internet.
Cybersecurity authorization and equipment protection are separate; nothing here is a safety certification. Mechanisms: [SECURITY_ARCHITECTURE.md](SECURITY_ARCHITECTURE.md).

## Assets

The ability to command the motor; the firmware the board runs and the key that signs it; the device key, CA and gateway keys, Wi-Fi passphrase and tokens;
recordings and their provenance, datasets and models; the computer itself (a firmware build runs code on it).

## Users

Viewer, operator, admin (tokens). Anyone with a login on the computer or physical access to the board is outside what tokens control.

## Trust boundaries and what crosses them

| Boundary | What is mitigated, and where | What is accepted or open |
|---|---|---|
| Browser to backend | Tokens and roles; Host allowlist (DNS rebinding); CORS list; WebSocket origin check; CSP and headers; body limits | Plain HTTP. No request rate limit. A script running in the page has the token |
| Vite development server | Binds to loopback unless a bind is asked for; the public development token is refused for wider binds | It is a development tool: do not expose it |
| Local network to backend | Loopback by default. A wider bind needs your own token | Tokens and data are readable on the network without a TLS front end |
| Board to backend (Wi-Fi) | TLS gateway, CA check by the board, device-key handshake, link accepted only from the gateway | The board does not authenticate motion commands. Whoever holds the CA or gateway key and can stand in the network path can command it |
| USB | Physical access to the port | No authentication for motion commands and any firmware can be written |
| SQL | Parsed single `SELECT`, locked DuckDB, limits | A query can use up to the cap of its own process, at most two at a time |
| Files | Name validation, owner-only secrets, write guard | The same user, administrators and backup operators can read secrets; most keys are not encrypted |
| Jobs (builds, flashing, warehouse, benchmarks) | Admin only for builds and flashing; fixed build files; secrets removed from the build environment; one at a time; time limits | **An admin can run code on the computer**: firmware source and declared libraries are compiled by PlatformIO on the host. Give admin only to people you would give the computer to |
| AI provider and Ollama | Ollama is local by default. The code assistant sends source to a configured provider only after explicit consent | A model answer is untrusted text; it cannot send a command by itself. A configured provider sees what is sent |
| Docker | Non-root, read-only, no capabilities, no devices, loopback publish, no default token | Plain HTTP inside loopback; the Docker host and its users are trusted |
| Dependencies and CI | Hashed lock, pinned actions and images, audit job | A compromised upstream release that was locked is not detected by hashing |

## Realistic attackers for a local rig

1. Another device or person on the same Wi-Fi: blocked from the API by loopback binding and tokens; can attack the access point itself and any port deliberately opened.
2. A web page in the operator's browser: blocked by the Host allowlist, CORS and bearer tokens (no cookies to ride on).
3. Another account or sandbox on the computer: can read any secret or backup whose folder permissions allow it. This was found and corrected for the known
   files on 23 December 2026: [CREDENTIALS_AND_ROTATION.md](CREDENTIALS_AND_ROTATION.md).
4. Someone with the board in their hands: can flash anything. Not mitigated in software.
5. A leaked backup or repository copy: holds device keys or other secrets if they were copied with the data.

## Not covered

Denial of service (flooding the API or the Wi-Fi), a compromised operating system or administrator, physical tampering, supply-chain compromise of the toolchain,
and any form of functional safety.
