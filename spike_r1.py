name: spike-r1
on:
  workflow_dispatch:
    inputs:
      chat_id:
        description: "6378786855"
        required: true
      channel:
        description: "@x7_o_7x"
        required: true
      msg_id:
        description: "5"
        required: true
jobs:
  run:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install requests
      - run: python spike_r1.py
        env:
          BOT_TOKEN: ${{ secrets.BOT_TOKEN }}
          CHAT_ID: ${{ inputs.chat_id }}
          CHANNEL: ${{ inputs.channel }}
          MSG_ID: ${{ inputs.msg_id }}
