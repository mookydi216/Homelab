# Your own plugin for the quick panel

Make a folder in `/home/ark/quickpanel/plugins/`, for example `90-hello`, with two files:

`about`, one line, parts separated by a tab: `Hello<tab>star<tab>My first plugin`

`run`, any script or program that may be started (`chmod +x run`):

```sh
#!/bin/sh
if [ "$1" = page ]; then
  printf 'H\tHello\n'
  printf 'A\thi\tSay hi\n'
  printf 'S\tlevel\tLevel\t40\tsun\n'
else                          # $1 = set, $2 = page, $3 = the line's name, $4 = its value
  printf 'M\tYou used %s\n' "$3"
fi
```

It shows up in the panel at once, nothing has to be restarted. It runs as the user `ark`, only while you look at its page.

| Line (parts separated by tabs) | What it is |
|---|---|
| `TITLE title` | name at the top |
| `H title` | small heading |
| `I label right note` | only tells something |
| `S name label 0-100 icon note` | slider |
| `W name label 0/1 note` | switch |
| `T name label index a,b,c note` | slider with steps |
| `C name label index a,b,c note` | choice |
| `A name label right note` | something to do |
| `K name label right note` | asks for text (`$QP_VALUE`) |
| `G p:90-hello/more label right note` | opens another page; `run page more` is asked |

Answers after a `set`: `M text` says something, `R` reads the page again, `P page` opens a page,
`D save|load|screenshot|menu|fast|quit` closes the panel and does it in the RetroArch game.

Icons: back bat bell cam chev clk code cup drop ear gear help key lock moon mus pad plug save shop spk srv star sun tv vol wifi.
In Python, `sys.path.insert(0, "/home/ark/quickpanel/plugins/_lib"); from qpl import *` gives ready-made helpers.
