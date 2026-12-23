# Credentials and rotation

Never commit a secret, put one in a report, or copy one into a test folder. Rotation is a deliberate act by the owner; nothing rotates automatically.

## Inventory

`<secrets>` is `TORQVA_SECRETS_DIR`, by default `%LOCALAPPDATA%\Torqva\secrets` (elsewhere `~/.config/Torqva/secrets`). `<data>` is `backend/data` or `TORQVA_DATA_DIR`.

| Credential | Stored | Used by | If exposed |
|---|---|---|---|
| Operator tokens | Only SHA-256 digests in `TORQVA_TOKENS`; the token itself with its user | API sign-in | Commands and data at that role |
| Development token | Public, in the launcher | Loopback development only | Nothing extra while servers stay on loopback |
| Device authentication key (one per board) | `<data>/device_keys.json` and the board's NVS | Backend and board handshake; signs configuration, OTA and Wi-Fi requests | Impersonation of backend or board for those requests |
| Release signing private key | `<secrets>/signing/`, or where `keygen` wrote it; `TORQVA_OTA_SIGNING_KEY` | Signing releases | Firmware the board accepts over the air |
| Signing passphrase | Typed, or `TORQVA_OTA_SIGNING_PASSPHRASE_FILE` | Signing | Opens an encrypted signing key |
| Release public key | `<secrets>/signing/`, `firmware/src/ota_pubkey.h` (git-ignored) | Backend and board verify | Not secret. Replacing it changes what a board will accept |
| Bench CA certificate and private key | `<secrets>/tls/`; certificate also in the board's NVS | Issues the gateway certificate | A gateway the board trusts |
| Gateway private key and certificate | `<secrets>/tls/` | TLS gateway | Impersonation of the gateway until the CA is replaced |
| Wi-Fi passphrase | The board's NVS; optionally encrypted in `<data>/saved_networks.json` with `<secrets>/network_vault.key` | Board, network switching | Access to the network |
| Provisioning images (`nvs*.csv`, `nvs*.bin`) | Wherever they were generated | Writing the board once | Passphrase, device key and CA certificate in clear. Delete after use |
| AI provider key | `TORQVA_AI_API_KEY` | Code assistant | Use of the provider account |
| Backups and copies of `<data>` | Wherever they were put | Restore | Everything above that was inside |

## File permissions of older keys (corrected 23 December 2026)

Seven private files (signing keys, one provisioning image, bench CA and gateway keys) and five backup copies of the device keys had inherited folder permissions that let a local group other
than the owner read them. With the owner's authorisation they were restricted to the owner and SYSTEM. Contents and checksums did not change, and the effective rights of that group and of its members are now
none. An administrator can still take ownership.

**The earlier exposure remains a reason to rotate.** Nothing shows that anyone read the files, and nothing shows that nobody did. Not rotated: that needs the owner's decision and, for most keys,
the board on USB. Priority: the release signing key the board trusts, then the device key, the CA with the gateway key, and the Wi-Fi passphrase in the provisioning image.

* Keys the application writes are owner-only from the start. A key copied by hand inherits the permissions of its folder: run `python -m torqva.access.file_acl --fix <file>...` from `backend/`
  after every copy or backup (`--check` only looks).
* Delete old keys and images no device needs.

## Keys of developer tools

A key given to a tool as a command-line argument can be read by every process of the same user and ends up in process listings and agent transcripts. Give it through the tool's environment
setting instead. When one was printed: create a new key in the provider's account, put it in the tool's configuration, restart the tool, check it, then revoke the old key there.

## Before rotating anything

* Have the board on the bench, motor power disconnected, with a working USB cable. USB flashing is the recovery path for every step.
* Back up the old keys and `<secrets>` to an owner-only place. A rollback needs them.
* **Do not** replace `TORQVA_OTA_SIGNING_KEY`, `TORQVA_OTA_PUBLIC_KEY` or the signing files before the board trusts the new key.
* **Do not** delete the old CA or device key before the board has proven the new one.
* **Do not** change the access point's passphrase before the board has a way to learn the new one.

## Recommended order

Restrict permissions, then: tokens, firmware signing key, CA and gateway, device key, Wi-Fi passphrase, then destroy old material. Do one at a time and verify it.

### Operator tokens (no board access)

`python -m torqva.access.auth`, replace the entry in `TORQVA_TOKENS`, restart the backend. Keeping both entries until users have switched avoids a lock-out.

### Release signing key

The firmware holds **one** compiled-in public key (`src/ota_pubkey.h`, verified in `communication/ota_esp32.cpp`). It cannot hold two. The hand-over works
because each image carries the key that will verify the next one.

0. Read the key fingerprint the board reports (`kfp`, shown with the firmware status) and confirm it is the key you call old. If it is not, no release you sign will
   install over the air and only USB works.
1. `python scripts/build/sign_firmware.py keygen --out-dir <private folder>` (new key, with a passphrase).
2. `export-header --pub <new public key>` writes `firmware/src/ota_pubkey.h`. Raise the firmware version.
3. Build **with the PlatformIO command line**. The Code Editor writes the header from `TORQVA_OTA_PUBLIC_KEY`, which must still be the old key.
4. Sign this image with the **old** key (`sign`), upload it and install it over Wi-Fi as usual. Alternatively flash it over USB, which needs no signature.
5. After it has confirmed, the board reports the new key fingerprint (`kfp`; a deployment is refused with "release key mismatch" while it differs from the backend's key).
6. Only now set `TORQVA_OTA_PUBLIC_KEY` and `TORQVA_OTA_SIGNING_KEY` to the new pair and restart.
7. Install one more release signed with the new key. Until then the other slot holds an image that trusts the old key.

Rollback: if the new image fails its self-test the board returns to the previous one, which trusts the old key; the old configuration is still in place. A manual
slot rollback after step 6 also restores trust in the old key, so keep the old private key until step 7 is done, then destroy it. After step 7, releases signed
with the old key no longer install, including older releases in the library. Downgrades need the explicit rollback option.

### Bench CA and gateway key

* Gateway key and certificate only (CA key safe): re-issue from the existing CA with `python scripts/development/ota_https_gateway.py make-cert --ip <address>
  --ca-dir <CA folder> --out-dir <empty folder>` and restart the gateway with the new files. The board needs nothing. The old gateway certificate stays valid
  until it expires (issued for 397 days), because the board checks no revocation list: if the old gateway **key** leaked, replace the CA.
* CA: the certificate is in the board's NVS and the staged Wi-Fi change carries only SSID, passphrase and address, so a new CA **needs USB**. Make the new CA,
  provision the NVS image with it (see [the Wi-Fi setup guide](../hardware/WIFI_SETUP_GUIDE.md)), then serve the gateway certificate issued by it. Between the
  two steps the board cannot connect. Rollback: provision the old CA again and serve the old certificate. The CA is issued for 825 days.
* Writing NVS replaces the whole partition. Use the provisioning tools, which carry the other values over, and check device identity, limits and enrolled tag afterwards.
  Whether all of them survive on the real board is NOT VERIFIED here.

### Device authentication key (needs USB)

`scripts/setup/provision_wireless.py --rotate-key` (or `provision_device_key.py --rotate` followed by writing the NVS image). The backend uses the new key at once, so
until the board has it, no authenticated session exists: OTA, configuration and Wi-Fi changes are refused. Rollback: restore the previous `device_keys.json` and
restart, or re-provision the board with it.

### Wi-Fi passphrase

Changing it on the access point first cuts the board off. Either provision the new value over USB, or move the board to a second network with the staged change
(Hardware or Firmware Manager, authenticated session required; it returns to the old network unless committed), change the access point, and move it back.
The board keeps the previous network until the new one is committed.

### Afterwards

Delete CSV and BIN images, remove old keys from backups you keep (or destroy those backups), and check permissions again with `file_acl`.

None of the board steps in this page has been performed as part of writing it: the procedures come from the source code. NOT VERIFIED on hardware.
