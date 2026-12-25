# Story templates

One folder per template. `template.toml` is its shape; `prompts/*.md` is what the AI is told.

| Prompt | Used to |
| --- | --- |
| `sort.md` | sort the writer's notes into the parts of the story |
| `suggest.md` | suggest one missing part |
| `draft.md` | write one passage or scene |
| `plan_season.md` | propose every episode: title, purpose, outline, setups, and open questions |
| `plan_part.md` | propose one episode's outline and timed scenes |
| `summary.md` | sum up a drafted episode for the ones after it |
| `check.md` | look for continuity problems in a drafted episode |

The last four are used only by a template that lists them under `steps`.

- **Changing a prompt**: edit the file. Running services read it again for their next job. Every story made with
  that template uses it, old ones too.
- **Changing the shape**: stories already started keep the shape they had. Raise `version` so you can tell them apart.
- **Shared prompts**: if a template has no file for a prompt it needs, `shared/prompts/` is used. The story page says
  which. To give a template its own, copy the shared file into its `prompts/` folder and edit that.
- **A new template**: copy a folder, change its `name`, and it appears on the New story page.

`plot.toml`, if a template of episodes has one, sets how plot beats are measured: the minutes for each size, and the limits
for thin, overstuffed, and lopsided. It is read afresh every time, for old stories too.

`script.toml`, if a template of episodes has one, makes its scenes film scripts instead of prose. It holds the share of silence,
how long an action or a picture may last, the most asides, and whether swearing and nudity are looked for. It is read afresh
too, so old stories switch with it. `prompts/script.md` then takes the place of `draft.md`, and can use the settings as
`{{silent}}`, `{{action}}`, `{{picture}}`, `{{asides}}`, and `{{clean}}` (the rule about swearing, or nothing). A step with a
`prompts/<name>_script.md` is sent that as well. `worker` is the oldest version of the workers that can write one.

With `told_from = true` under `[scene]`, each scene can name whose perspective it is told from. An empty one is not sent.

`comedy = "entry:<slot>"` names the slot that makes a story a comedy, and needs a section whose `role` is `"joke"`. A
comedy is sent `prompts/<name>_comedy.md` after the usual prompt, for each one that has such a file.
`lines = "<section>"` lets the entries in that section, usually the characters, have sample lines.

Words in double braces are filled in: `{{fields}}` (the parts notes can be sorted into), `{{parts}}`, `{{minutes}}`,
`{{part}}` (such as "episode"). Keep the names of the JSON fields a prompt mentions, because the code checks the answers for them.

Mistakes are reported on the New story page, with the file and what is wrong.
