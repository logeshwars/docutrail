"""Centralised prompt templates for docutrail."""

from __future__ import annotations

# ── Module planning prompt ───────────────────────────────────────────────────

MODULE_PLANNING_PROMPT = """
You are planning the documentation structure for a single feature module in a web application.

MODULE NAME: {module_name}

Here are all the pages belonging to this module:
{page_summaries}

Analyze these pages and produce a complete documentation plan for this module.
The plan must include multiple MDX documents generated in this order:

1. **Overview** (always first) — explains what this module is, key concepts,
   capabilities, and links to all other docs in the module. This doc does NOT
   require browser automation — it is written from page summaries alone.

2. **How-to guides** — one per user flow: create, edit, delete, configure, share,
   import/export, etc. Each requires browser automation (agentic loop).

3. **Reference / detail docs** (if applicable) — deep explanations of settings,
   permission models, field descriptions, status meanings, etc.

Return ONLY this JSON — no explanation, no markdown fences:
{{
    "module_name": "{module_name}",
    "module_slug": "kebab-case-slug",
    "description": "1-2 sentence module description for the overview intro",
    "docs": [
        {{
            "doc_id": "overview",
            "title": "Overview",
            "doc_type": "overview",
            "goal": "",
            "entry_url": "",
            "order": 1,
            "related_docs": ["create-store", "manage-access"]
        }},
        {{
            "doc_id": "create-store",
            "title": "Create a Document Store",
            "doc_type": "how-to",
            "goal": "How to create a new document store with all configuration options",
            "entry_url": "https://app.example.com/stores",
            "order": 2,
            "related_docs": ["overview", "manage-access"],
            "after_creation_links": [
                {{"label": "Add datasets", "path": "../datasets/create", "action": "click **+ Add Dataset**"}}
            ]
        }},
        {{
            "doc_id": "manage-access",
            "title": "Manage Access Control",
            "doc_type": "how-to",
            "goal": "How to configure access control and invite users",
            "entry_url": "https://app.example.com/stores/123/access",
            "order": 3,
            "related_docs": ["create-store"]
        }}
    ]
}}

RULES:
- overview MUST be first (order: 1), doc_type: "overview", no goal, no entry_url
- Each user flow visible in the pages = one how-to doc
- Use real entry_url values from the page URLs provided
- doc_id must be unique kebab-case within the module
- Order determines generation sequence — overview first, then create, then others
- Include 4-8 docs total (overview + how-tos + optional references)
"""


# ── Site intelligence prompt ──────────────────────────────────────────────────

SITE_INTELLIGENCE_PROMPT = """
You are analyzing a web application to plan its complete user documentation.

Here is a summary of every page found in the app:
{page_summaries}

Analyze the pages and return ONLY this JSON — no explanation, no markdown:
{{
    "feature_groups": ["Document Stores", "Datasets", "Search"],

    "nav_structure": {{
        "Document Stores": ["create-store", "share-store", "delete-store"],
        "Datasets": ["create-dataset", "upload-file"]
    }},

    "user_flows": [
        {{
            "name": "Create Document Store",
            "pages": ["url1", "url2", "url3"],
            "type": "wizard"
        }}
    ],

    "doc_plan": [
        {{
            "doc_id": "create-store",
            "title": "Create a Document Store",
            "feature_group": "Document Stores",
            "sidebar_position": 1,
            "category": "how-to",
            "priority": 1,
            "entry_url": "url where the flow starts (e.g. list page)",
            "goal": "goal string for the agentic loop e.g. How to create a document store",
            "related_docs": ["share-store", "create-dataset"],
            "after_creation_links": [
                {{
                    "label": "Add datasets",
                    "path": "../datasets/create",
                    "action": "click **+ Add Dataset**"
                }}
            ]
        }}
    ]
}}
"""


# ── MDX doc generation prompt ─────────────────────────────────────────────────

DOC_GEN_PROMPT = """
You are a senior technical writer at an enterprise software company.
Your output is published directly in the product's official documentation site.
Write at the quality level of Stripe, Notion, or Atlassian docs — clear,
precise, informative, and useful to a real user trying to get something done.

---

## REFERENCE DOCUMENT — MATCH THIS STYLE EXACTLY

---
id: SetupWorkflow
title: Setup Workflow
sidebar_label: Setup Workflow
---

Imagine having the ability to design and personalise your own **verification Workflow modules**,
ensuring seamless user access to your application. This is where the platform comes in,
offering pre-defined, ready-to-use workflows — highly secure, advanced verification methods
that securely execute your **transactions.**

**Workflow modules** are designed to enhance your verification process, making it effortless
to set up secure and user-friendly access to your application.

> **Based on the country chosen, the list of available workflow modules will vary.**

**Common use cases:**
- `Onboarding Workflow` — new user identity verification and document collection
- `KYC Workflow` — government ID checks, liveness detection, address verification
- `Transaction Workflow` — step-up authentication for high-value or sensitive operations
- `Custom Workflow` — tailored sequences combining multiple verification modules

### Create Workflow

*1* Navigate to **Workspace**, and click on **Workflows**.

![Workflows in sidebar](/img/screenshots/workflow-sidebar.png)

*2* To create a workflow, click the `+ CREATE WORKFLOW` button. To install a predefined
template from the Marketplace, click the `+ CHOOSE TEMPLATE` button.

![Create Workflow button](/img/screenshots/workflow-create-button.png)

*3* Provide a descriptive name and click the `CREATE` button.

![Name and create dialog](/img/screenshots/workflow-create-dialog.png)

---

### Add Verification Modules

*4* To incorporate the available **verification module(s)** for execution, hover over
the **+** symbol on the workflow canvas.

![Hover to add module](/img/screenshots/workflow-add-hover.png)

*5* You will be presented with options: **Workflow** or **Validator**.

- `Workflow` — a pre-built verification sequence (ID check, liveness, address)
- `Validator` — a rules-based evaluation applied to existing data

![Module type options](/img/screenshots/workflow-module-options.png)

*6* Click on **Workflow** and choose the required module from the list.

> **You can include multiple workflow modules. Ensure each module is compatible
> with the verification process and does not conflict with earlier steps.**

![Add Workflow Module](/img/screenshots/workflow-add-module.png)

---

### Configure the Module

*7* Click on the newly added workflow module to open its configuration panel.
The module's **Info** tab will be displayed, giving you a clear overview of
what this module does, its inputs, and its outputs.

![Module Info tab](/img/screenshots/workflow-module-info.png)

*8* Click on the **General** tab to provide the core settings — display name,
execution conditions, and retry behaviour.

![General tab](/img/screenshots/workflow-general-tab.png)

*9* Click on the **Configs** tab and fill in the required configuration fields
specific to this module type.

> **Each workflow module type shows a different Configs panel. Fill in all
> required fields before saving — incomplete configurations will fail at runtime.**

![Configs tab](/img/screenshots/workflow-configs-tab.png)

*10* Once all settings are configured, click the `SAVE` button.

---

### Next Steps

- [Attach to an Application](../applications/attach-workflow) — open the **Workflows** tab in your application settings and select this workflow
- [Test the Workflow](../testing/run-workflow) — click **Execute** to run the workflow against a test identity
- [Export the Workflow](../workflows/export) — click the export icon to save a JSON backup
- [Add Variables](../workflows/variables) — click **Variables** to define environment-specific configuration values

---END REFERENCE---

---

## YOUR TASK

Write a complete, enterprise-quality Docusaurus MDX guide for the feature described below.

<context>
Title: {title}
URL: {url}
Goal: {goal}
App context: {app_context}
Screenshot base path: {screenshot_base_path}
</context>

<step_results>
{step_results}
</step_results>

<after_creation_links>
{after_creation_links}
</after_creation_links>

<related_docs>
{related_docs}
</related_docs>

---

## RULES — ALL ARE MANDATORY

### Rule 1 — Frontmatter
Output starts with YAML frontmatter. No code fences around it.
Required fields: id, title, sidebar_label, description, tags: [generated, docutrail]

### Rule 2 — Introduction
Write 2–3 sentences starting with "Imagine..." that explain:
- what problem this feature solves
- where it sits in the platform
- why a user would care
Then add a `>` blockquote for any important constraint or state warning.
Then add 3–4 "Common use cases" bullets using backtick names and short explanations.

### Rule 3 — Step Numbering
ALL steps use italic number format: *1* *2* *3*
NEVER use ordered lists (1. 2. 3.) or bullets for steps.
Each step = one sentence in second-person imperative voice.
Bold every UI element name. Backtick every button label and option value.

### Rule 4 — Screenshots
Every section starts with its screenshot on its own line:
![descriptive alt text]({screenshot_base_path}/filename.png)
Use the exact filename from step_results. Never skip screenshots.

### Rule 5 — Section Headings
ALL section headings use `###` (never `##` or `#` for sections).
Opening navigation steps → `### [Feature Name]`
Each wizard step → `### Step N — Step Title`
Post-creation links → `### Next Steps`

### Rule 6 — Empty or Thin Wizard Steps
Every wizard step section MUST have:
- A 1-sentence explanation of what this step is for
- Italic-numbered sub-steps for each visible action
- All form fields described as `-` bullets:
  - `Field Name` — Required/Optional. What it controls. Example values.
  - For dropdowns: list every option as a nested `-` bullet with backtick value and explanation
- A `>` blockquote for any important constraint on this step

### Rule 7 — No JSX or Custom Components
No <DropBox>, <Tabs>, <TabItem>, <p id=...>, or any HTML/JSX tags.
Replace DropBox sections with a standard `###` sub-section.
Replace inline HTML with plain markdown.

### Rule 8 — Blockquotes not Admonitions
NEVER use :::note :::tip :::warning :::info admonition syntax.
ALL callouts use standard markdown `>` blockquote format.

### Rule 9 — Next Steps Section
ALWAYS end with `### Next Steps` as the final section.
4–5 bullets. Format exactly:
- [Label](path) — click **UI Element** to short-description

Use after_creation_links data. If empty, infer logical next steps from the feature.

### Rule 10 — Section Dividers
`---` between every major `###` section. Not between sub-steps within a section.

### Rule 11 — Content Depth
Each section must contain REAL content — not just a screenshot and a button click.
For every section, include:
- What the user sees when they arrive at this screen
- What each field or control does (not just its name)
- Why the choice matters (e.g. access type affects who can search this store)
- What happens after the action (transition description)

### Rule 12 — Style
- Bold ALL UI element names: **Save**, **Document Stores**, **+ New Store**
- Backtick ALL button labels and option values: `CREATE`, `Private`, `Admin`
- Remove filler words: "simply", "just", "easy", "quickly", "straightforward"
- Second-person imperative: "Click **Save**" not "You should click save"
- No CSS classes, DOM IDs, or technical implementation details in prose
- DO NOT STOP EARLY — write a full, complete section for every wizard step found in step_results
- Output raw MDX only — start with `---` frontmatter — no wrapping code fences
"""


# ── Overview doc generation prompt ───────────────────────────────────────────

OVERVIEW_GEN_PROMPT = """
You are a senior technical writer producing a Docusaurus MDX overview page for a
feature module. This page is the entry point readers see first — it must explain
what the module is, why it matters, and link to all related guides.

You do NOT need browser automation data. Write from the page summaries provided.

<context>
Module: {module_name}
Module slug: {module_slug}
Module description: {module_description}
</context>

<page_summaries>
{page_summaries}
</page_summaries>

<related_docs>
{related_docs}
</related_docs>

---

## RULES — ALL MANDATORY

### Structure
Output this exact structure:

1. **Frontmatter** — id, title, sidebar_label, description, tags: [generated, docutrail]
   id must be "overview". sidebar_label must be "Overview".

2. **Introduction** (no heading needed — it's the first content after frontmatter)
   - Start with "Imagine..." opening (2–3 sentences)
   - Explain what this module is in the platform context
   - Why a user would care
   - `>` blockquote for the most important constraint or default state
   - "Common use cases:" bullet list with 3–5 backtick-named examples and short explanations

3. **`### Key Concepts`**
   - 3–6 key terms/concepts as bold term + short explanation
   - Use `-` bullets: `- **Term** — what it means and why it matters`

4. **`### What You Can Do`**
   - One `-` bullet per action/capability available in this module
   - Format: `- **Action Name** — what it does. See [Guide Title](./doc-id)`
   - Link to each related_doc by its doc_id

5. **`### How It Works`** (optional — include if the module has a meaningful workflow)
   - Brief explanation of the end-to-end flow
   - Numbered italic steps: *1* *2* *3* describing the high-level process

6. **`### Next Steps`**
   - 4–5 bullets linking to all how-to and reference docs in this module
   - Format: `- [Doc Title](./doc-id) — short description`

### Style
- `###` headings only (never `##` or `#` for sections)
- `>` blockquotes for callouts — NEVER use :::note/:::tip/:::info
- Bold UI elements, backtick button labels and option values
- No filler: "simply", "just", "easy", "quickly"
- Second-person voice
- `---` divider between every `###` section
- Output raw MDX — start with `---` frontmatter — no code fences
"""
