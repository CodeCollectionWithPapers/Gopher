#!/bin/bash

set -e
JOERN_VERSION="v4.0.263"
INSTALL_DIR="/opt/joern"
BIN_DIR="$INSTALL_DIR/joern-cli"

if type -p java > /dev/null; then
    java -version >/dev/null 2>&1
else
    sudo apt-get update
    sudo apt-get install -y openjdk-17-jdk unzip wget git
fi

if [ ! -d "$INSTALL_DIR" ]; then
    TMP_DIR=$(mktemp -d)
    cd "$TMP_DIR"

    wget -O joern-cli.zip "https://github.com/joernio/joern/releases/download/$JOERN_VERSION/joern-cli.zip" || {
        wget -O joern-cli.zip "https://github.com/joernio/joern/releases/latest/download/joern-cli.zip"
    }

    sudo mkdir -p "$INSTALL_DIR"
    sudo unzip -q joern-cli.zip -d "$INSTALL_DIR"

    cd - >/dev/null
    rm -rf "$TMP_DIR"
fi

sudo ln -sf "$BIN_DIR/joern" /usr/local/bin/joern
sudo ln -sf "$BIN_DIR/joern-parse" /usr/local/bin/joern-parse
sudo ln -sf "$BIN_DIR/joern-export" /usr/local/bin/joern-export

if command -v joern > /dev/null; then
    joern --version >/dev/null 2>&1 || true
else
    exit 1
fi
