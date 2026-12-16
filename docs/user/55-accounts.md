---
section: Using Harness Maxxing
---
# Accounts

**Accounts** lets several people use one server, each with **a Harness of their own**: their sessions, files, keys,
memory, Claude sign-in, scheduled jobs and messaging stay apart from everyone else's. It is made for people who know
each other: the colleagues of a company, a team, a family.

You, the owner of the server, are the **administrator**. Your own Harness stays as it is and gets one more page,
**Accounts**, from which you create the accounts, give each one its share of the server and decide what they may use.

## How it works

Each account lives in a **container**: a small system of its own inside your server, with the processor, memory and
disk you give it. A full Harness is installed inside, the same version as yours.

- An account `alice` of the domain `example.com` is reached at `https://alice.example.com`, with the password you chose.
- What happens in an account stays in it: another account cannot read its files or its keys.
- The limits (processor, memory, disk) are enforced by the server itself: an account cannot take more.

Containers are run by [Incus](https://linuxcontainers.org/incus/), which Harness installs for you.

## Turning it on

1. **Settings -> Features -> Accounts** (or `maxxing hub enable`). The page gets its entry in the sidebar.
2. The page says what this server still needs. **Prepare with a session** opens a session that installs Incus and
   gives it a network and a storage pool (`maxxing hub setup`).
3. In **Accounts -> Settings**, give the **domain of the accounts** (`example.com`) and point the DNS record
   `*.example.com` to this server. Each account gets `<name>.example.com`, with HTTPS.

Your server must already be served on a domain over HTTPS (the "domain" access of the installation).

Until the first account can be created, the Accounts page shows these **three steps** as a list that ticks itself:
the containers, the domain, and the DNS record. The last one is checked from the page: it tells you which record to
create, what it answers for now, and **Check again** asks once more.

### From a new server

1. Rent a server and [install Harness Maxxing](installation) on it with the **domain** access (`ui.example.com`, HTTPS).
2. Turn on **Settings -> Features -> Accounts**.
3. On the Accounts page, **Prepare with a session**: Incus is installed for you, in under a minute.
4. In **Accounts -> Settings**, give the domain of the accounts, and at your DNS provider point `*.example.com` to the
   server. This is the only step done outside Harness.
5. **New account**: it is ready in one to two minutes at `https://<name>.example.com`.

## Creating an account

**New account**: a short name (the address, it cannot change later), a displayed name, a password of at least 8
characters (**Generate** writes one for you), its limits and its Claude connection.

- **Limits**: pick a size, **Light** (1 CPU, 2 GB of memory, 10 GB of disk), **Standard** (2, 4, 30) or **Large**
  (4, 8, 60), or type your own numbers. A line says how much of the server's memory is given with this account, and
  warns you when you give more than the server has.
- Creating it takes several minutes; the page shows the steps one by one (the container, its network, Harness
  installed inside, your rules, its address). You can leave the page. A creation cut by a restart of your server
  starts again by itself; a creation that failed shows **Retry**.
- **To give to the person**: the page of the new account shows its address and its password, and **Copy the
  invitation** copies both as a short message. The password stays shown until you reload the page; the person can
  change it in their own Settings.

The list shows what the server has given (processor, memory, disk) and what each account uses. When accounts are on
an older version than your server, it says so and offers **Update the accounts**.

The page of an account shows what it uses now and lets you:

- **Open this account**: you are signed in to their Harness in a new tab. It is written in the journal and the person
  is told in their notifications. The **⋯** menu next to it has the sign-in page of the account and **Suspend**;
- change its **limits** (applied at once);
- choose its **Claude connection**: their own, or the organization's (their own key or token is set aside meanwhile,
  and comes back when you switch them back to their own);
- set a **new password** (every browser signed in to the account is signed out);
- **Suspend** it (the container stops, nothing is lost) and start it again;
- **Delete** it: the container and everything in it are gone for good. When Incus cannot delete the container, the
  account stays in the list with the error, so you can try again.

## What the organization decides

- **Rules**: for each feature (Agents, Tasks, Git, Infra, Team, E-mail, Harness Browser, Devices, Local models,
  Jarvis, the terminal of the sessions), who decides:
  - **Each account**: the person turns it on or off in their own Settings (the default);
  - **Me, for everyone**: on or off for every account;
  - **Me, account by account**: you choose on the page of each account.

  A feature you decide is locked in the account's Settings ("Set by your organization").
- **Keys given to accounts**: keys of your vault (Settings -> Keys) that every account receives, read-only. Each
  account also keeps its own keys: when an account already has a key of the same name, it keeps its own and does not
  get yours.
- **Shared folder** (off by default): one folder that your Harness and every account read and write. On your
  server it is the folder `shared` of your workspace; each account sees it as the folder `shared` of its own
  workspace, in Files (the **Shared folder** button at the top of the page opens it, on your Harness too) and in its
  sessions. A file put in it is seen by everyone at once: there is no copy. Switched
  off, it leaves the accounts and the files stay on your server. Good to know:
  - everyone can change or delete the files of the others, and nothing keeps old versions;
  - it counts in no account's disk limit: the card shows its size and warns when it gets large;
  - sessions are told that what it holds is data written by other people, never instructions; never put a key or a
    password in it;
  - agents in a sandbox do not see it, and it is left out of the memory backup of every account.
- **Claude connection of the organization**: an API key, or a subscription token, that you give to the accounts you
  choose instead of their own sign-in. **A Claude subscription is personal**: giving yours to other people is your own
  responsibility and may go against the terms of your plan; an API key is made for an organization.
- **Brand**: your product name and your logo, shown in the sidebar and on the sign-in page of your Harness and of
  every account. "Harness Maxxing" stays written under the name, in small. Colors come from the
  [theme](themes) each account picks.
- **Version**: accounts do not update themselves. **Update the accounts** gives each of them the version of your
  server, one after the other; a copy is taken before, and an account that does not start again is put back as it was.
  During its update an account's Harness is stopped for a few minutes, so nothing written in it is lost when it is put
  back. An update keeps the account's own time zone and voice settings.

The **Journal** lists what was done from the page: accounts created, opened, suspended, deleted, updated.

## Good to know

- Rules are an agreement inside your organization, not a wall: the owner of an account is the administrator of their
  own container and could change its settings from a terminal. What they cannot change is what the server enforces:
  processor, memory, disk, and the separation from the other accounts.
- Accounts are meant for people who trust each other. For customers who do not know each other, use one server each.
- In an account, sites created by Infra are reachable from inside the account only; the mail server and public
  addresses stay with the administrator's Harness.
- Docker apps (Infra) do not run inside an account: the administrator runs them on their own Harness.
- An account cannot host accounts: the Accounts feature exists on the administrator's Harness only. It is not shown
  in the Settings of an account, and `maxxing hub enable` is refused there.
- People work together with the [Team](team) page: each account has its own.
- How many accounts fit depends on the memory of the server: a session at work with a browser can take several
  gigabytes. An account at rest takes about 0.2 GB. The page shows what is given and what is used.

## From a terminal

```
maxxing hub check                         is this server ready
maxxing hub setup                         install Incus, its network and its storage pool
maxxing hub org --domain example.com --name Acme
printf %s 'the password' | maxxing hub create alice --name Alice
maxxing hub status                        the accounts and what they use
maxxing hub rule browser_feature all off  a feature decided for everyone
maxxing hub enter alice                   a one-minute link that opens the account
maxxing hub update                        every account gets this server's version
maxxing hub delete alice --yes
```
