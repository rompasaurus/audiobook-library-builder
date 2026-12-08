#!/bin/bash
# Tells the worker on THIS Mac to finish the books it is building and then exit (nothing is lost).
echo stop > "$HOME/abw/STOP"
echo "Created $HOME/abw/STOP - the worker exits after its current books."
