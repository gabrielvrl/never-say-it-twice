# never-say-it-twice

A Claude Code plugin that gives Claude a project memory. It remembers what was
agreed and why (with who said it and when), brings each rule back only where it
applies, retires rules when their condition is met, learns from failures, keeps
`CLAUDE.md` short, and blocks an action when a written rule keeps being broken.

Work in progress: the sections below are filled in as the plugin is built.

## Install

```
/plugin marketplace add gabrielvrl/never-say-it-twice
/plugin install never-say-it-twice@never-say-it-twice
```

## What it writes, and where

- `.claude/never-say-it-twice/memory.json` in your project: every rule and
  lesson, with `why`, `who`, `when` and `applies_to`.
- A managed block in your project's `CLAUDE.md` for durable rules.

Secrets are redacted before anything is written. The plugin makes no network
calls and no model calls of its own.
