"""Small helpers shared by the library and the command line."""

import re


#: A Plone UID: 32 lowercase hexadecimal characters.
UID_RE = re.compile(r"^[0-9a-f]{32}$")
_RESOLVEUID_RE = re.compile(r"(?:^|/)resolveuid/([0-9a-f]{32})(?=$|[/?#])")


def uid_from_ref(ref: str) -> str:
    """UID named by a reference, if the reference names one.

    Two forms name a UID: ``uid:<UID>`` and a ``resolveuid`` link, the way
    Volto stores internal links (``../resolveuid/<UID>``,
    ``https://example.org/resolveuid/<UID>/@@download/file``).

    :param ref: A path, URL or UID reference.
    :returns: The UID, or an empty string when ``ref`` is a plain path or URL.
    """
    ref = ref.strip()
    if ref.startswith("uid:"):
        uid = ref[4:]
        if not UID_RE.match(uid):
            raise ValueError(f"Not a valid UID: {uid!r}")
        return uid
    match = _RESOLVEUID_RE.search(ref)
    return match.group(1) if match else ""


def resolveuid_url(uid: str, suffix: str = "") -> str:
    """Link to an item by UID, in the form Volto stores in blocks.

    :param uid: UID of the item.
    :param suffix: Text appended to the link, such as ``#section`` or
        ``/@@download/file``.
    :returns: ``../resolveuid/<UID><suffix>``.
    """
    return f"../resolveuid/{uid}{suffix}"


#: Joins a workflow id and a state id in ``workflow_states`` values.
STATE_SEPARATOR = "|"


def format_state(workflow_id: str, state_id: str) -> str:
    """A value of ``workflow_states``, for searching by an item's state in a workflow.

    Sites with collective.multiworkflow index the state of each item in every
    workflow of its chain as ``<workflow-id>|<state-id>``, in the
    ``workflow_states`` index, and report the same values on items and
    search results.

    :param workflow_id: Id of the workflow, such as ``foundation_member_workflow``.
    :param state_id: Id of the state in that workflow, such as ``active``.
    :returns: ``<workflow-id>|<state-id>``.
    """
    return f"{workflow_id}{STATE_SEPARATOR}{state_id}"


def parse_state(value: str) -> tuple[str, str]:
    """Split a value of ``workflow_states`` into its workflow id and state id.

    :param value: A value such as ``foundation_member_workflow|active``.
    :returns: The workflow id and the state id.
    :raises ValueError: If the value holds no ``|``.
    """
    workflow_id, separator, state_id = value.partition(STATE_SEPARATOR)
    if not separator:
        raise ValueError(f"Not a workflow_states value: {value!r}")
    return workflow_id, state_id
