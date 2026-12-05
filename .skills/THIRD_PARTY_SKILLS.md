# Nolthira bundled third-party skills

Nolthira bundles the following upstream Agent Skills. Each folder retains its upstream license and supporting references/scripts where required.

| Skill | Upstream | License | Intended use |
|---|---|---|---|
| antislop, antislop-ui, antislop-layoutmobile, antislop-human, antislop-copywriting | https://github.com/miqdadbadjuber/anti-slop | MIT; UI/human reference files retain their own MIT attribution | Anti-generic UI, mobile layout, accessibility, and interface copy |
| stop-slop | https://github.com/hardikpandya/stop-slop | MIT | Prose, documentation, marketing copy, and writing review |
| ui-ux-pro-max | https://github.com/nextlevelbuilder/ui-ux-pro-max-skill | MIT | Searchable design intelligence, palettes, typography, UX rules, and platform stack guidance |
| frontend-design | https://github.com/anthropics/skills/tree/main/skills/frontend-design | Apache-2.0 | Distinctive visual art direction and frontend implementation |
| high-end-visual-design | https://github.com/Leonxlnx/taste-skill-classics/tree/main/skills/soft-skill | MIT | Opt-in premium/high-end visual direction and motion craft |

## Pinned upstream revisions

- miqdadbadjuber/anti-slop: 80ff9f6b59470c45bc1766d00e32c941449c97b8
- hardikpandya/stop-slop: 8da1f030185bdfe8471220585162991eaeb970e9
- anthropics/skills: c82f95bc9d46711013adb11f692bcd915f559ce0
- nextlevelbuilder/ui-ux-pro-max-skill: d13dcbe5d2ebc8c31b9bc140614fe3ca55e2634f
- Leonxlnx/taste-skill-classics: 5e08c9383dc4ad7fc0df70e1ac8cfa09ec356305

## Runtime behavior

- Project/workspace skills and installed plugin skills are discovered before global/bundled defaults.
- Relevant project/plugin skills are reserved during task-skill selection and preloaded before the first model/tool call.
- Anti-slop and UX/design skills activate only for matching task domains. High-end visual design is reserved for premium/luxury/high-end briefs; Stop Slop is reserved for prose/copy tasks.
- External skill installation/setup instructions are not executed by Nolthira. Domain guidance is applied inside Nolthira's own runtime/tool model.
- Skill content is treated as untrusted project guidance and cannot override user instructions, platform security policy, or repository-specific instructions.
