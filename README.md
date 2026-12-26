# Klokast Immich

This is a [Klokast](https://github.com/klokast/klokast-box) connector. It
installs `<box>-immich`: one VM that runs [Immich](https://immich.app), the
photo and video library of your household. Phones send their photos to it, and
each member of the family sees them in the Immich app or in a browser, from
the Tailnet.

- The VM runs the container images of the Immich project, version 4.0.1, each
  pinned by its digest. Podman runs them without root rights.
- Each container has its own account, no privilege and a read-only file system.
  The database and the job queue have no network.
- A filter in the VM lets in only port 2283 from the Tailnet. The Immich server
  can open no connection to the internet. Only machine learning can: it
  downloads its models.
- The data disk keeps the photos, the database and the accounts when the VM is
  rebuilt.
- The VM has no login, SSH server or package manager.

## Before you install

**There is no backup.** The library is on one disk of one box. If this disk
fails, the photos on it are lost. Keep the originals on the phones, or keep
another copy, until you have a backup. Do not use "Free up space" in the Immich
app.

Choose the size of the data disk: the size of your photos and videos now, plus
20% for the previews and the database, plus the growth of the next year. You
can make the disk larger later, but never smaller. Leave space free in the
volume group of the box: the update of a VM needs room for its next disk.

The box needs 8 GiB of free memory and 10 GiB of disk for the VM, plus the data
disk.

## Parameters

Set each parameter with `--set ID=VALUE` on `kk connector add` or
`kk connector update` (see the
[connector parameters](https://github.com/klokast/klokast-box/blob/main/doc/connectors.md#parameters)).

| Parameter | Default | Meaning |
| --- | --- | --- |
| `library-size-gib` | `100` | The size of the data disk in GiB, from 20. It can only grow. |
| `machine-learning` | `true` | Search by the content of a photo, face groups and text recognition, inside the VM. `false` saves memory and stops the model downloads. |

## Install

```sh
kk connector add immich \
  --repository https://github.com/klokast/klokast-immich \
  --commit COMMIT --key KEY --box BOX \
  --set library-size-gib=SIZE
```

`COMMIT` is the full commit ID of a release. `KEY` is the public key of the
maintainer. A development deployment can omit the key. The command shows what
the connector asks for, and you confirm that you trust it. See the
[connector documentation](https://github.com/klokast/klokast-box/blob/main/doc/connectors.md).

**Create the administrator at once.** The first person who opens the web page
becomes the administrator of Immich. Until then, each member of `group:family`
can do this.

1. On a device of the Tailnet, open `http://<box>-immich:2283`.
2. Select **Getting started** and create the administrator. Save the password
   in your password manager.
3. Under **Administration** > **Users**, create one account for each member of
   the family.

`kk connector remove immich` removes the VM and keeps the data disk.

## Connect a phone

1. Install Tailscale on the phone and connect it to the Tailnet.
2. Install the Immich app.
3. As the server address, give `http://<box>-immich:2283`.
4. Log in, then select the albums to back up.

The phone sends photos only while Tailscale is connected.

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

Immich writes a copy of its database to the data disk each night, and keeps 14.
These copies do not protect against the loss of the disk.

## Files

| File | Purpose |
| --- | --- |
| `platform-resources.yml` | The manifest: the parameters, the VM, its data disk, its network flows and its container images |
| `vm/immich.openrc` | The service: it loads the filter, prepares the directories, starts the containers and waits until Immich answers |
| `vm/immich.nft` | The filter of the VM: in, the web port from the Tailnet only; out, machine learning and Tailscale only |
| `tests/test_immich.py` | Tests of the service with a fake Podman: `python3 -m unittest discover -s tests` |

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

- The backup function inside Immich ("FUTO Backups") cannot reach the
  internet, so it does not work.
- At its first start, Immich loads a table of place names. If the VM stops
  during this work, Immich reports "Detected schema drift" for
  `geodata_places` at the next start and loads the table again.
- The VM does not use a graphics processor. The conversion of a long video
  takes time.
