# Left to do

What is known to be unfinished. Add to it when you leave something undone; take a line out when it is done.

## MISTER PLIS

- **Release keys:** `mister_plis/releasekeys.py` has none yet, so releases and git updates aren't signed. Needs the
  maintainer's key.
- **Jobs through the sync:** a job renamed on the server reaches the clients, but a rename on a client, and deleting a
  job on either side, don't travel.
- **A client and an older server:** a client follows its server's commit, downgrades included; there is no minimum
  server version a client refuses to go below.
- **The client app on the lab's notes:** attaching files and replying to a note work only on the server; a client
  sends text notes and opens their files.
- **Clients and a cloud folder** for results (not started; first check what the university allows).
- **Certificate pinning** for a server with Caddy's `tls internal` isn't built: use a certificate the clients trust,
  or plain HTTP on the lab's own network.
- `modules/inventory/tests/test_consumables.py::test_the_list_as_shown` fails now and then under load (timing).

## Other repositories

- **mister-plis-client:** signing the Mac and Windows apps (optional; the Mac app is signed ad hoc).
- **reagent-inventory-png:** `EDITING.md` still names "System & updates → Reagents: inventory on GitHub" (now
  Settings → Reagents & consumables).
- **tools-png:** the PAM-imaging workbook test needs scikit-image.
