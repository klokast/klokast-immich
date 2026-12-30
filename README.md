# Klokast Immich

This is a [Klokast](https://github.com/klokast/klokast-box) connector. It
installs [Immich](https://immich.app), the photo and video library of your
household, on one box, and a backup of it on a second box. Phones send their
photos to Immich, and each member of the family sees them in the Immich app or
in a browser, from the Tailnet.

- The **active** box runs Immich in the VM `<box>-immich`.
- The **passive** box has the same VM without Immich. Each night it copies the
  photos and the database from the active box. It can become the active box.

- The VM runs the container images of the Immich project, version 4.0.1, each
  pinned by its digest. Podman runs them without root rights.
- Each container has its own account, no privilege and a read-only file system.
  The database and the job queue have no network.
- The VM lets in only the Tailnet: the web port 2283, the copy between the two
  VMs, and the operations of the controllers. The Immich server can open no
  connection to the internet. Only machine learning can: it downloads its models.
- The data disk keeps the photos, the database, the accounts and the copies
  when the VM is rebuilt.
- The VM has no login, SSH server or package manager.

## Before you install

Choose two boxes in different homes. The active box is the one near most of the
phones.

**Until the first copy is complete, there is no backup.** The operation `health`
of the passive box then ends with `ok`. A backup is proven only after a restore:
[move Immich to the passive box](#move-immich-to-the-passive-box) once and back
before you delete an original from a phone. Do not use "Free Up Space" in the
Immich app before that.

Choose the size of the data disk, the same for both boxes: the size of your
photos and videos now, plus 20% for the previews and the database, plus the
growth of the next year. The copies share their unchanged files, so they need
space only for the photos that somebody deleted in the last 12 months. You can
make the disk larger later, but never smaller. Leave space free in the volume
group of each box: the update of a VM needs room for its next disk.

Each box needs 8 GiB of free memory and 10 GiB of disk for the VM, plus the
data disk.

## Parameters

Set each parameter with `--set ID=VALUE` on `kk connector add` or
`kk connector update` (see the
[connector parameters](https://github.com/klokast/klokast-box/blob/main/doc/connectors.md#parameters)).

| Parameter | Default | Meaning |
| --- | --- | --- |
| `library-size-gib` | `100` | The size of the data disk of each box in GiB, from 20. It can only grow. |
| `machine-learning` | `true` | Search by the content of a photo, face groups and text recognition, inside the VM. `false` saves memory and stops the model downloads. |

## Install

```sh
kk connector add immich \
  --repository https://github.com/klokast/klokast-immich \
  --commit COMMIT --key KEY --box ACTIVE --box PASSIVE \
  --set library-size-gib=SIZE
```

`COMMIT` is the full commit ID of a release. `KEY` is the public key of the
maintainer. A development deployment can omit the key. The command shows what
the connector asks for, and you confirm that you trust it. See the
[connector documentation](https://github.com/klokast/klokast-box/blob/main/doc/connectors.md).

**Create the administrator at once.** The first person who opens the web page
becomes the administrator of Immich. Until then, each member of `group:family`
can do this.

1. On a device of the Tailnet, open `http://<active box>-immich:2283`.
2. Select **Getting started** and create the administrator. Save the password
   in your password manager.
3. Under **Administration** > **Users**, create one account for each member of
   the family.

**Then connect the two VMs.** Each VM accepts only the one certificate of the
other VM. Give each its certificate, once:

```sh
kk app immich certificate --box ACTIVE  | kk app immich peer-certificate --box PASSIVE
kk app immich certificate --box PASSIVE | kk app immich peer-certificate --box ACTIVE
kk app immich backup-now --box PASSIVE
```

The first copy of 100 GB takes about 10 hours between two homes. See the result
with `kk app immich health --box PASSIVE`.

`kk connector remove immich` removes the VMs and keeps the data disks.

## Connect a phone

1. Install Tailscale on the phone and connect it to the Tailnet.
2. Install the Immich app.
3. As the server address, give `http://<active box>-immich:2283`.
4. Log in, then select the albums to back up.

The phone sends photos only while Tailscale is connected.

## Backup

Each night Immich writes a dump of its database at 02:00 UTC. The passive box
starts its copy at 03:00 UTC: first the dumps, then the photos. It fetches only
what is new.

- Immich on the active box does not need the passive box or the connection
  between them. When the connection stops, the copy continues after 10 minutes,
  and again each 10 minutes, until it is complete. It keeps each file that it
  has, and the received part of a large file. A copy that a stop of the VM
  interrupted continues when the VM starts. Until a copy is complete, the older
  copies stay as they are.
- It keeps the newest 7 copies, the first copy of each of the last 5 weeks, and
  the first copy of this month and of the 12 months before it. Each is a
  complete library in `backup/copies/<date>` on the data disk.
- The active box cannot change or delete a copy. It only lets the passive box
  read. A photo that somebody deletes in Immich stays in the older copies.
- Once each 30 days the passive box loads the newest dump into an empty
  database, and compares each photo with its checksum there.
- `kk status <passive box>-immich` and the operation `health` show the age of
  the last copy, its error, and the result of the last check. They fail when the
  last copy or its database dump is older than 3 days, or when the check found
  a fault.
- The previews and the converted videos are not in a copy. Immich makes them
  again.
- The copies are not encrypted on the disk of the passive box: who holds this
  disk can see the photos, as on the active box.
- A photo that a phone sends after the copy is only on the active box until the
  next night.

| Operation | Box | Purpose |
| --- | --- | --- |
| `health` | Each | Show if Immich answers, or the state of the backup |
| `backup-now` | Passive | Start a copy now |
| `certificate` | Each | Show the public certificate of the VM |
| `peer-certificate` | Each | Set the certificate of the other VM |

## Move Immich to the passive box

Do this when the active box is lost, or to exchange the two boxes. For an
exchange, first make the copy current: in Immich, under **Administration** >
**Job Queues** > **Create job**, select **Create Database Dump**, then run
`kk app immich backup-now --box PASSIVE` and wait until `health` shows it.

```sh
kk connector remove immich
kk connector add immich ... --box NEW_ACTIVE --box NEW_PASSIVE --set library-size-gib=SIZE
```

Give the other parameters and the commit as in the first installation. The
removal stops both VMs, so there are never two libraries. The disks stay. If it
stops before the end, run the same command again before `add`.

- The new active box restores its newest copy: it loads the dump and links the
  photos. `kk app immich health --box NEW_ACTIVE` shows its progress. Then log
  in as administrator, and under **Administration** > **Job Queues** start
  **Generate Thumbnails** and **Transcode videos** with **All**.
- A box that was active and is now passive keeps its library as a complete copy
  of that day, and its last database in `previous`. The next
  copy of the same day replaces this copy. Photos that came in after the last
  copy, and that the other box thus never got, stay in `backup/kept` on the data
  disk, and `health` shows their number. No copy deletes them. There is no
  operation yet to read them or to put them back into Immich.
- To use a new passive box, give the certificates again as in the installation.
- Each phone needs the new server address.

**When a box is lost,** its controller cannot answer, and `kk` then changes
nothing. First remove the box from the controllers of the Platform; see
[controller recovery](https://github.com/klokast/klokast-box/blob/main/doc/platform-deploy.md#controller-recovery).
Then use the same two commands. Each stops at the job of the lost box and names
the steps that remain: run the step of the other box. Keep the lost box as the
passive box until you replace it.

## Privacy

- Traffic between a phone and the VM is plain HTTP inside the encrypted
  connection of Tailscale. The VM is not on the home LAN or the internet.
- The map of Immich loads its tiles from `tiles.immich.cloud`. The browser or
  the app asks for them, so this server sees which regions you look at. An
  administrator can disable the map under **Administration** > **Settings**.
- The VM does not ask for new Immich versions, and it sends no usage data.
- Machine learning downloads its models from Hugging Face. No photo leaves the
  VM.

## Update

A new release of this connector changes the image digests. `kk connector
update immich --commit COMMIT` builds a new VM and keeps the data disk. Immich
changes its database at the first start of a new version, and it cannot go
back. Read the release notes of Immich before an update to a new major version.

Start a copy with `backup-now` before such an update.

## Files

| File | Purpose |
| --- | --- |
| `platform-resources.yml` | The manifest: the parameters, the VM, its data disk, its network flows and its container images |
| `vm/immich.openrc` | The service: it loads the filter, makes the key of the VM and starts the programs for the role of the box |
| `vm/library` | Start and stop the containers; restore the library from a copy; keep the library of a box that becomes passive |
| `vm/backup` | Active: let the other VM read the photos. Passive: copy, keep the copies, and check them |
| `vm/operation` | The operations |
| `vm/common` | The accounts, the directories and the database functions that these programs share |
| `vm/immich.nft` | What each account can reach |
| `tests/test_immich.py` | Tests of the programs with fake tools: `python3 -m unittest discover -s tests` |

## The copy

The passive VM runs `rsync` in TLS 1.3 (`stunnel`) to port 8730 of the active
VM. Only the VMs of this application reach this port. The keys are ML-DSA-87,
the key exchange is `SecP384r1MLKEM1024` and the cipher is
`TLS_AES_256_GCM_SHA384`. Each key is made in its VM and never leaves it.

- On the active VM, `rsync` can read each file of the library and write none.
- On the passive VM, `rsync` runs without a right, in its own process space.
  After the copy, each file belongs to `root` and is read-only.
- The dump comes from the active box, so the passive box loads it in a container
  that has no network and no photos.

## Containers

| Container | User | Network | Data |
| --- | --- | --- | --- |
| `server` | 1000 | Port 2283, and machine learning | `photos`, and the sockets of the database and the job queue |
| `machine-learning` | 1001 | Port 3003 on 127.0.0.1, and HTTPS to the internet | `models` |
| `postgres` | 999 | None | `database` |
| `valkey` | 998 | None | None |

The database has no password. Its socket is in a directory that only the server
container gets.

## Known limits

- The address of the server changes when Immich moves to the other box.
- The passive VM has the same memory as the active VM, because it must be able
  to run Immich.
- The backup function inside Immich ("FUTO Backups") cannot reach the
  internet, so it does not work.
- At its first start, Immich loads a table of place names. If the VM stops
  during this work, Immich reports "Detected schema drift" for
  `geodata_places` at the next start and loads the table again.
- The VM does not use a graphics processor. The conversion of a long video
  takes time.
