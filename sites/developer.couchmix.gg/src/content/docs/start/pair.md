---
title: Pair your console
description: Connect your computer to a Couchmix console, enter the code on the TV, and switch between paired consoles.
---

Pair once per computer and console. This lets the [development kit](/docs/start/install/)
send games over SSH. If you set up pairing when you flashed the console, you
can go straight to [your first game](/docs/start/first-game/).

## Find the console

Connect both devices to the same home network. Wi-Fi and Ethernet both work.
On the console, open **Settings → About → Developer mode**. If it's off, choose
**Turn on**. Leave the launcher open while you pair.

On your computer, run this command.

```sh
couchmix find
```

Look for your console's name and ID. If you see several consoles, compare the
ID with **Console ID** under **Settings → About**.

## Enter the code

```sh
couchmix pair
```

1. Look for **Allow this computer?** on the TV. Check the computer name.
2. Type the six digits from the TV into your terminal and press Enter.
3. Wait for **Codes match** in the terminal. Then select **Allow** on the TV.

If the codes differ or you didn't start the request, choose **Don't allow**.
If the prompt expires, run `couchmix pair` again. Once paired, run
`couchmix dev` in your game folder.

## If the console doesn't appear

Open **Settings → About** on the console and look for **Address**. If it
says **Not connected**, connect to your network first. Guest Wi-Fi can
prevent devices from reaching each other.

Try the address directly, replacing the example with the one on your TV.

```sh
couchmix find --host 192.168.1.42
couchmix pair --console 192.168.1.42
```

If a game is running, press **Home** so you can see the pairing request.

## Switch consoles

Use the ID from `couchmix find` in place of `012345abcdef`. To pair a
second console and use it for one session, run these commands.

```sh
couchmix pair --console 012345abcdef
couchmix dev --console 012345abcdef
```

Run `couchmix use 012345abcdef` to make it the default. If you run that
command inside a project, it also updates the project's
[console setting](/docs/reference/config/#console).

## Remove a pairing

Run `couchmix forget 012345abcdef` to remove the saved pairing from this
computer. The console still has the computer's key. To revoke access, turn
developer mode off on the console. Turning it back on lets you pair again.
