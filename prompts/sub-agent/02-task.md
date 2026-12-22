---
section: task
order: 2
required: true
mode: all
variables:
  - parent_context
  - task
---

{{parent_context}}YOUR TASK:
{{task}}

If a skill is referenced, activate it first with skill_load(id) using its exact id, then
follow the instructions it returns. Any tools or sub-commands described in a SKILL.md are not registered
tools — implement them with shell or file_read as needed.
