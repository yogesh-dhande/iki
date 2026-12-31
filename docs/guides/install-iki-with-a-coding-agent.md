# Install Iki with a coding agent

A coding agent such as Claude Code or Codex can set Iki up for you: on a
Linux server or VM for your lab, on your own Linux machine, or on your Mac or
Windows laptop. Iki ships a setup guide written for agents, the
[`iki-install` skill](../../.agents/skills/iki-install/SKILL.md). Following
it, the agent:

1. asks you where Iki runs, who signs in, and where backups go;
2. downloads the installer and verifies its signature;
3. checks the machine with the installer's preflight, and corrects what it
   finds with you;
4. installs Iki;
5. verifies it: Iki's health check, your first sign-in and a first project;
6. configures backups and runs the restore test;
7. upgrades Iki later, from a recovery point it has just proved restores.

The agent runs the same commands as [Install Iki on one server](../installer.md).
Iki's tests check both guides against the software they describe. Each
installer command parses with the installer's own options, and each
`iki-server` command with Iki's. The commands that stage a new invitation and
change the sign-in run against Iki in a test. Each preflight check has its
remedy in the skill, and each installer message it quotes is one the
installer says.

## What you do yourself

Some steps are yours, so that no secret passes through the agent:

- **Write the private files** in your own terminal, when the agent asks: your
  identity provider's client secret in the first administrator's settings,
  and the credentials of a backup bucket or share. The agent gives the
  installer only their paths.
- **Sign in.** With a passkey, you open your one-time enrolment link from its
  private file in a browser. With your organization's sign-in, the first
  administrator signs in through the identity provider. Either way within 30
  minutes of the install.
- **Keep the recovery kit.** It holds the key that reads the backups. Move it
  to your organization's password manager or safe and delete its file.
- **Run root commands** if sudo asks for your password. The agent hands them
  to you.

## Give the skill to your agent

Use the skill from the Iki release you're installing, so it matches that
release's installer. For Claude Code, put it in your skills folder:

```bash
TAG=v0.1.0 # The Iki release you'll install.
mkdir -p ~/.claude/skills/iki-install
curl -fsSL -o ~/.claude/skills/iki-install/SKILL.md \
  "https://raw.githubusercontent.com/yogesh-dhande/iki/$TAG/.agents/skills/iki-install/SKILL.md"
```

Agents that read [Agent Skills](https://agentskills.io) find it the same way in
their own skills folder. Any other agent can read it at its address. Then ask,
for example:

> Install Iki on this server for the kinase screening lab, following the
> iki-install skill. People sign in through the institute's OpenID Connect
> provider, and backups go to our S3 bucket.

> Set up Iki on my Mac for me to try, with the sample data, following
> https://github.com/yogesh-dhande/iki/blob/v0.1.0/.agents/skills/iki-install/SKILL.md

The agent asks before anything it would otherwise guess, and stops with the
installer's own message when something needs you, such as DNS that doesn't
resolve yet or a port another service holds.
