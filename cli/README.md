# holoburn command-line client

A thin client for the HoloBurn REST API. One file (`holoburn.py`), standard library only, Python 3.11 or newer.

Install:

```sh
pipx install ./cli                                              # from a checkout
pipx install "git+https://github.com/Tymec/holoburn#subdirectory=cli"
# or just download cli/holoburn.py and run it with python3
```

It needs a Script (REST) key: create one in HoloBurn under Settings > Assistants. Then:

```sh
holoburn login                    # asks for the URL and the key (the key is not echoed)
holoburn library list
holoburn library import model.glb --name "Bust"
holoburn generate hologram --library ITEM_ID --wait
holoburn iso list
holoburn iso download OUTPUT_ID -o disc.iso
holoburn burn OUTPUT_ID           # dry run: checks the ISO and the drive, burns nothing
holoburn burn OUTPUT_ID --real --wait   # asks the owner to approve in HoloBurn
```

Settings come from `--url` / `--key`, then `HOLOBURN_URL` / `HOLOBURN_KEY`, then the file `holoburn login` saves (mode 0600, in `~/.config/holoburn/config.json`; override with `HOLOBURN_CONFIG`). Avoid `--key`: it shows up in process lists.

Add `--json` to any command for JSON on stdout. Progress goes to stderr. Run `holoburn --help` for the exit codes. Fields without a flag can be passed with `--set name=value` (repeatable), for example `holoburn generate hologram --library ID --set views=5 --set turn=8`.

A real burn is never started by a key on its own: `--real` files a request and the owner approves it in HoloBurn. The client does not try to get around that.
