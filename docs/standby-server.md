# A standby server

A standby server is a second machine that keeps a current copy of your hub. If the main server breaks, you press one
button on the standby and the hub runs there. You don't need one to use OpenPrintHQ.

## What you need

- A second machine that can run the installer: another computer, or a virtual machine on another host.
- One place both machines reach for the backups: a network share mounted on both, an S3-compatible bucket, or an SFTP
  server. A folder that is only on the main server's own disk is lost with it.
- Free disk space on the standby: about three times the size of a full backup, room for the hub itself, and as much as
  your model files take.

## Set it up

1. On the main server, open Settings, Backups and check where the backups go. Turn on "Keep a standby server ready". The
   databases are now copied every hour, beside the full backup each night.
2. On the second machine, install the installer as on the first, and accept the agreement.
3. On its first page, choose "Make this a standby server instead". Give it the place the backups go and the backup
   passphrase.
4. It fetches the newest copy, checks it, brings the model files over and downloads the programs the hub needs. The
   first time, the model files take as long as copying them does. Its page says "Ready to take over"
   when it has everything. The main server's Backups page shows the standby too.

The standby switches itself to the installer version the main server runs, so the two always match.

## Take over

1. Switch the main server off. If it is broken but still on, unplug it or stop its virtual machine. Two running hubs
   could both send jobs to the same printers.
2. Open the standby's page, tick that the main server is off, and press "Take over". It refuses while the hub's
   address still answers.
3. Point the hub's name at the standby: in your router or DNS, use the address its page shows. A Cloudflare tunnel
   moves by itself.

The hub is back as it was at the last copy: databases at most an hour old, files (model files, pictures,
timelapses) from the last nightly backup. If the model files are turned off on the main server's Backups page, its page
says so: the models are then listed, but their files are missing. A print that was running goes on in the printer, and the hub picks up its state.

## When the old main server comes back

It finds a signed note at the backup place, stops its hub within a minute or so, and says so on the installer's own
page (`http://ADDRESS:18367/manage/`). If it can't reach the backup place, it can't know: keep it off the network until
the share, bucket or SFTP server is back. On its page you choose:

- **Make this the standby server.** It removes its own older copy of the hub, except
  the model files, and follows the other server.
- **Run the hub here.** Switch the other server off first. The hub starts from the data still on this machine; what
  happened on the other server meanwhile is not in it. To bring that along, make this machine the standby first, then
  take over.

## What it doesn't do

It never takes over by itself: from one machine, a broken main server and a broken network cable look the same. It
doesn't change your DNS, and it doesn't keep the two servers in step to the second.
