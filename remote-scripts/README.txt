AUDIOBOOK WORKERS - other computers help convert the audiobook library
=====================================================================

dookintel (the PC with the audiobook drive) runs a job server. Other computers on Tailscale run a worker:
it downloads one book's source files, converts them to a single .m4b on its own CPU and sends the result
back. dookintel checks every book again before it goes into F:\MEDIA\Audiobooks Proper.
Workers never touch the library or the original files.

Requirements: Tailscale connected on that computer, dookintel switched on.

WINDOWS (moople, dooktv-1)
  Start : double-click  "Windows - start worker.cmd"
          (first run installs Python, ffmpeg and mutagen automatically via winget/pip)
  Stop  : Ctrl+C in the worker window, or
          double-click "Windows - stop worker after current books.cmd" (finishes running books first)
  Files : C:\abw (temporary downloads/encodes; cleaned up after each book)

MAC (MacBook Pro M1 Max)
  Start : double-click "Mac - start worker.command", or in Terminal:
            bash "/Volumes/TV Shows 3/Audiobook Workers/run-worker-mac.sh"
          (checks + installs Homebrew/ffmpeg/Python/mutagen first, then runs)
  Stop  : Ctrl+C, or  bash "<this folder>/stop-worker-mac.sh"  (finishes running books first)
  Files : ~/abw

LINUX (CachyOS desktop + laptop; also Arch / Debian / Ubuntu / Fedora)
  First : Tailscale must be up:   sudo systemctl enable --now tailscaled && sudo tailscale up
  Start : open this folder from the network (\\dookintel\TV Shows 3\Audiobook Workers), then
            bash "<this folder>/run-worker-linux.sh"
          (checks + installs ffmpeg/Python with pacman/apt/dnf - asks for sudo - then runs)
          If the file manager cannot give you a terminal in the share: copy this whole folder to your
          home folder and run it from there:   bash ~/"Audiobook Workers"/run-worker-linux.sh
  Stop  : Ctrl+C, or  echo stop > ~/abw/STOP  (finishes running books first)
  Files : ~/abw
  Two computers must not have the same name: if they do, add  --name laptop  to the command on one.

Options: more/fewer parallel books (default = CPU cores - 1):
  Windows: "Windows - start worker.cmd" -threads 4      Mac: bash run-worker-mac.sh --threads 8

DOOKINTEL ITSELF
  "dookintel - start server and build.cmd"  after a restart: starts the job server + this PC's own build
  "dookintel - status.cmd"                  progress (per computer), failed books, recent server activity

If a worker is switched off mid-book, that book goes back into the queue (immediately when the worker
starts again, otherwise after 30 minutes). Nothing is half-delivered.

token.txt holds the access key for the job server - keep it on this drive only.
Source code + documentation: C:\CodingProjects\audiobook-library-builder (github: rompasaurus/audiobook-library-builder)
