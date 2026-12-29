"""What roles/gateway_api checks in the inventory before it installs anything (its tasks/check.yml).

The messages of token_faults have a token's name or its place in the list, never the token."""

import ipaddress
import re

NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
# In this order, as fpgas.online-gw wants them.
RIGHTS = (["read"], ["read", "power"], ["read", "upload"], ["read", "power", "upload"])


def token_faults(entries):
    """What is wrong with gateway_api_tokens: a list of messages, empty if nothing is."""
    if not isinstance(entries, list) or not entries:
        return ["it must be a list with an entry {name, token, rights} for each web server"]
    faults, names, tokens = [], set(), set()
    for number, entry in enumerate(entries, 1):
        who = f"entry {number}"
        if not isinstance(entry, dict):
            faults.append(f"{who}: is not {{name, token, rights}}")
            continue
        name, token = entry.get("name"), entry.get("token")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            # not shown: somebody may have put the token there
            faults.append(f"{who}: the name is missing, or is not small letters, digits and '-'")
        else:
            who = name
            if name in names:
                faults.append(f"{who}: the name is there twice")
            names.add(name)
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            faults.append(f"{who}: the token is missing, or is not 43 letters, digits, '-' and '_' with nothing after "
                          "them, as `fpgas-gw token` prints it")
        elif token in tokens:
            faults.append(f"{who}: another entry has the same token")
        else:
            tokens.add(token)
        if entry.get("rights") not in RIGHTS:
            faults.append(f"{who}: rights must be [read], [read, power], [read, upload] or [read, power, upload], in "
                          "this order")
        if entry.keys() - {"name", "token", "rights"}:
            faults.append(f"{who}: has more than name, token and rights")
    return faults


def not_addresses(callers):
    """Those of gateway_api_allow_from that nginx would not take as an address or a network."""
    if not isinstance(callers, list):
        return ["(it is not a list)"]

    def is_one(caller):
        if not isinstance(caller, str) or not re.fullmatch(r"[0-9a-fA-F:.]+(/[0-9]+)?", caller):
            return False
        try:
            ipaddress.ip_network(caller)  # also refuses a network with bits of a host
        except ValueError:
            return False
        return True

    return [str(caller) for caller in callers if not is_one(caller)]


class FilterModule:
    def filters(self):
        return {"gateway_api_token_faults": token_faults, "gateway_api_not_addresses": not_addresses}
