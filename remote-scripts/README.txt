AUDIOBOOK WORKERS - other computers help convert the audiobook library
=====================================================================

The SERVER PC (the one with the audiobook drive) runs a job server. Other computers on Tailscale run a
worker: it downloads one book's source files, converts them to a single .m4b on its own CPU and sends the
result back. The server PC checks every book again before it goes into the library.
Workers never touch the library or the original files.

SETUP (once): put these two files next to the scripts (they are git-ignored, keep them private):
  token.txt   the access key - copy of <work dir>\remote_token.txt on the server PC (created on first start)
  server.txt  the job server address, e.g.  http://100.64.0.1:8765   (the server PC's Tailscale IP)
Share this folder with the other computers (e.g. as a network share), or copy it to them.
Requirements on every worker: Tailscale connected, server PC switched on.

WINDOWS
  Start : double-click  "Windows - start worker.cmd"
          (first run installs Python, ffmpeg and mutagen automatically via winget/pip)
  Stop  : Ctrl+C in the worker window, or
          double-click "Windows - stop worker after current books.cmd" (finishes running books first)
  Files : C:\abw (temporary downloads/encodes; cleaned up after each book)

MAC
  Start : double-click "Mac - start worker.command", or in Terminal:
            bash "/Volumes/<share>/<this folder>/run-worker-mac.sh"
          (checks + installs Homebrew/ffmpeg/Python/mutagen first, then runs)
  Stop  : Ctrl+C, or  bash "<this folder>/stop-worker-mac.sh"  (finishes running books first)
  Files : ~/abw

LINUX (Arch / CachyOS, Debian / Ubuntu, Fedora)
  First : Tailscale must be up:   sudo systemctl enable --now tailscaled && sudo tailscale up
  Start : bash "<this folder>/run-worker-linux.sh"
          (checks + installs ffmpeg/Python with pacman/apt/dnf - asks for sudo - then runs)
          If your file manager cannot give you a terminal inside the network share: copy this whole folder
          to your home folder and run it from there:   bash ~/"<this folder>"/run-worker-linux.sh
  Stop  : Ctrl+C, or  echo stop > ~/abw/STOP  (finishes running books first)
  Files : ~/abw

Without a share (Mac/Linux): the server hands out the scripts itself:
  curl -fsS -o ~/run-worker-linux.sh "http://SERVER:8765/bundle/run-worker-linux.sh?token=TOKEN"
  ABW_SERVER=http://SERVER:8765 ABW_TOKEN=TOKEN bash ~/run-worker-linux.sh

Options: more/fewer parallel books (default = CPU cores - 1):
  Windows: "Windows - start worker.cmd" -threads 4      Mac/Linux: bash run-worker-....sh --threads 8
Every computer needs its own name (default: its hostname). If two share one, add  --name laptop  on one.

THE SERVER PC ITSELF
  "Server PC - start server and build.cmd"  after a restart: starts the job server, the SSD stager and
                                            this PC's own build (only what is not already running)
  "Server PC - status.cmd"                  progress per computer, failed books, recent server activity
  When this folder is a copy (e.g. on a share), put repo.txt next to the scripts with the path of the
  project folder (e.g. C:\CodingProjects\audiobook-library-builder).

If a worker is switched off mid-book, that book goes back into the queue (immediately when the worker
starts again, otherwise after 30 minutes). Nothing is half-delivered.
