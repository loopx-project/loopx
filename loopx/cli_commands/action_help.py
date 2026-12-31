"""Show an action's grammar without changing the parser or reading state."""
from __future__ import annotations

import argparse
import sys
import textwrap
from collections.abc import Mapping


class ActionHelp(argparse.Action):
    def __init__(self, option_strings, dest, *, command_dest, action_fields,
                 common_fields, show_index, **kwargs):
        super().__init__(option_strings, dest, nargs=0, **kwargs)
        self.command_dest = command_dest
        self.action_fields = action_fields
        self.common_fields = common_fields
        self.show_index = show_index

    def __call__(self, parser, namespace, values, option_string=None):
        command = getattr(namespace, self.command_dest, None)
        allowed = self.action_fields.get(command)
        if command is None and self.show_index:
            # An index of the registered actions and public flags. The selected
            # action below owns the detailed grammar and conditional rules.
            formatter = parser.formatter_class(prog=parser.prog)
            formatter.add_usage("%(prog)s <action> --goal-id GOAL_ID [options]", [], [])
            formatter.add_text(parser.description)
            wrap = textwrap.TextWrapper(width=formatter._width, break_on_hyphens=False, break_long_words=False)
            actions = wrap.fill("Actions  " + "  ".join(self.action_fields))
            formatter.add_text(next(a.help for a in parser._actions if a.dest == self.command_dest))
            flags = [flag for a in parser._actions if a.help != argparse.SUPPRESS
                     for flag in a.option_strings]
            options = wrap.fill("Options across actions  " + " ".join(flags))
            parser._print_message(f"{formatter.format_help()}\n{actions}\n\n{options}\n", sys.stdout)
        elif allowed is None:
            parser.print_help()
        else:
            fields = set(allowed) | set(self.common_fields) | {self.dest}
            actions = [action for action in parser._actions if action.dest in fields]
            formatter = parser.formatter_class(prog=f"{parser.prog} {command}")
            # Option declarations below retain the complete action grammar.
            # A second long list in usage only repeats it (and can itself be
            # truncated before the descriptions). Keep parser-required inputs.
            required = [action for action in actions if action.required]
            optional = argparse.Action([], dest="options", metavar="options", nargs="?")
            formatter.add_usage(None, [*required, optional], [])
            formatter.add_text("Options for this action. Conditional requirements and "
                               "state/authority checks still apply. Global --registry "
                               "and --runtime-root go before the command.")
            for group in parser._action_groups:
                selected = [action for action in group._group_actions if action in actions]
                if selected:
                    formatter.start_section(group.title)
                    formatter.add_arguments(selected)
                    formatter.end_section()
            parser._print_message(formatter.format_help(), sys.stdout)
        parser.exit()


def install_action_help(parser: argparse.ArgumentParser, *, command_dest: str,
                        action_fields: Mapping[str, frozenset[str]],
                        common_fields: frozenset[str], show_index: bool = False) -> None:
    # Replace only argparse's presentation action; the actual grammar stays intact.
    old = parser._option_string_actions.get("--help")
    if old is not None:
        parser._remove_action(old)
        for group in parser._action_groups:
            if old in group._group_actions:
                group._group_actions.remove(old)
        for flag in old.option_strings:
            parser._option_string_actions.pop(flag, None)
    parser.add_argument("-h", "--help", action=ActionHelp, command_dest=command_dest, show_index=show_index,
                        action_fields=action_fields, common_fields=common_fields,
                        help="Show help for the selected action and exit.")
