---
myst:
  html_meta:
    "description": "Read and run the workflows of items that follow more than one, on sites with collective.multiworkflow."
    "property=og:description": "Read and run the workflows of items that follow more than one, on sites with collective.multiworkflow."
    "property=og:title": "Work with items in several workflows"
    "keywords": "Plone, plone-client, workflow, collective.multiworkflow, transitions, history, search"
---

(howto-several-workflows)=

# Work with items in several workflows

This guide shows you how to read and run every workflow of an item on a site with [collective.multiworkflow](https://collective.github.io/collective-multiworkflow/).
That add-on lets an item follow additional {term}`workflows <workflow>` beside the one that sets its `review_state`.

plone-client needs no setting for it.
The same code works on sites with and without the add-on.

The examples use the demo of collective.multiworkflow: a `Profile` content type whose membership is tracked by `foundation_member_workflow`, beside its publication workflow.

(howto-several-workflows-read)=

## Read every workflow of an item

{meth}`~plone_client.managers.workflow.WorkflowManager.chain` returns one entry per workflow.
The workflow that sets `review_state` comes first.

```python
for workflow in client.workflow.chain("/profiles/ortegas"):
    transitions = [entry["@id"].rsplit("/", 1)[-1] for entry in workflow["transitions"]]
    print(workflow["workflow_id"], workflow["state"]["id"], transitions)
```

```text
simple_publication_workflow published ['retract']
foundation_member_workflow active ['lapse']
```

On a site without the add-on, and for an item in one workflow, `chain()` returns one entry in the same shape.
Its `workflow_id` and `title` are `None`, because `plone.restapi` does not report them.
An item without a workflow, such as an image, returns an empty list.

From the command line, `plone-client workflow` lists the transitions of the first workflow under `transitions`.
For an item in several workflows, it also lists each workflow under `workflows`.

```shell
plone-client workflow /profiles/ortegas -f workflows
```

```json
{
  "workflows": [
    {
      "workflow_id": "simple_publication_workflow",
      "title": "Simple Publication Workflow",
      "state": {"id": "published", "title": "Published"},
      "transitions": ["retract"]
    },
    {
      "workflow_id": "foundation_member_workflow",
      "title": "Membership",
      "state": {"id": "active", "title": "Active"},
      "transitions": ["lapse"]
    }
  ]
}
```

The MCP tool `get_workflow` adds the same `workflows` key.

(howto-several-workflows-run)=

## Run a transition of another workflow

Run it like any other transition.

```python
client.workflow.transition("/profiles/ortegas", "lapse", comment="Renewal window closed")
```

```shell
plone-client workflow /profiles/ortegas lapse --comment "Renewal window closed"
```

The answer reports `review_state`, which a transition of another workflow does not change.
Read the new state with `chain()`.

```python
membership = client.workflow.chain("/profiles/ortegas")[1]
print(membership["state"]["id"])
```

```text
lapsed
```

(howto-several-workflows-history)=

## Read the history of one workflow

On a site with the add-on, every entry of `@history` carries a `workflow_id`.
It is `None` for a versioning entry.

```python
history = client.history.list("/profiles/ortegas")
membership = [e for e in history if e["workflow_id"] == "foundation_member_workflow"]
```

```shell
plone-client history /profiles/ortegas -f action,workflow_id
```

Entries on sites without the add-on have no `workflow_id`.
Read it with `entry.get("workflow_id")` in code that runs on both.

(howto-several-workflows-search)=

## Search by the state in another workflow

The add-on indexes the state of every item in each of its workflows, in the `workflow_states` index.
Each value joins a workflow id and a state id with `|`.
{func}`~plone_client.utils.format_state` builds one.

```python
from plone_client.utils import format_state

active = client.search.search(
    portal_type="Profile",
    workflow_states=format_state("foundation_member_workflow", "active"),
)
```

Items and search results carry the same values in a `workflow_states` list.
{func}`~plone_client.utils.parse_state` splits one into its workflow id and state id.

```{warning}
A site without the add-on has no `workflow_states` index.
It ignores the criterion and returns every item that matches the rest of the query.
Search by `workflow_states` only on sites that run the add-on.
```

(howto-several-workflows-limit)=

## Limit the transitions a client runs

The `transitions` setting of a profile names transitions by id, whatever workflow they belong to.
To let a client run membership transitions and nothing else, list them.

```shell
plone-client profile add members --url https://example.org --transition activate --transition lapse
```

{ref}`reference-configuration` describes the setting.

```{seealso}
The [REST API reference of collective.multiworkflow](https://collective.github.io/collective-multiworkflow/reference/rest-api.html) describes every key it adds to `@workflow`, `@history`, and the content of items.
```
