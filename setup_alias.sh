#!/bin/bash

# Get the absolute path of the current directory
SODA_PATH=$(pwd)

# Create a wrapper script in /usr/local/bin or similar if you have sudo
# But for a local user, adding an alias to .zshrc is safer.

echo "Setting up soda-agent alias..."
ALIAS_CMD="alias soda='python3 $SODA_PATH/cli.py'"

if [ -f ~/.zshrc ]; then
    if ! grep -q "alias soda=" ~/.zshrc; then
        echo "$ALIAS_CMD" >> ~/.zshrc
        echo "✅ Added 'soda' alias to ~/.zshrc"
    else
        echo "ℹ️ 'soda' alias already exists in ~/.zshrc"
    fi
    echo "Please run 'source ~/.zshrc' to use the command."
elif [ -f ~/.bashrc ]; then
    if ! grep -q "alias soda=" ~/.bashrc; then
        echo "$ALIAS_CMD" >> ~/.bashrc
        echo "✅ Added 'soda' alias to ~/.bashrc"
    else
        echo "ℹ️ 'soda' alias already exists in ~/.bashrc"
    fi
    echo "Please run 'source ~/.bashrc' to use the command."
fi

# Make cli.py executable just in case
chmod +x cli.py

echo "---"
echo "You can now call the agent using:"
echo "python3 cli.py list"
echo "OR (after source)"
echo "soda list"
