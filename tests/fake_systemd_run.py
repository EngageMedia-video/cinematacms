"""Stand in for `systemd-run --quiet --collect --pipe --wait` on a host without systemd.

The command runs in the foreground with the properties that a deploy script passes: User, Group, WorkingDirectory
and EnvironmentFile, and the variables of --setenv, which EnvironmentFile overrides as in systemd. EnvironmentFile=
keeps an unquoted value as written, apart from the whitespace around it. Any other form of line is refused, so a test
cannot pass on a quoting rule that this stand-in and systemd read differently.
"""

import re
import subprocess
import sys

PLAIN_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=([^'\"\\]*)")
FLAGS = {"--quiet", "--collect", "--pipe", "--wait"}


def environment_file(path):
    variables = {}
    with open(path) as lines:
        for line in lines:
            line = line.strip()
            if not line or line[0] in "#;":
                continue
            assignment = PLAIN_ASSIGNMENT.fullmatch(line)
            if assignment is None:
                sys.exit(f"fake systemd-run reads no line of this form: {line}")
            variables[assignment[1]] = assignment[2].strip()
    return variables


def main(arguments):
    properties, environment = {}, {"PATH": "/usr/bin:/bin"}
    while arguments and arguments[0].startswith("-"):
        option = arguments.pop(0)
        if option == "-p":
            name, value = arguments.pop(0).split("=", 1)
            properties[name] = value
        elif option.startswith("--setenv="):
            name, value = option.removeprefix("--setenv=").split("=", 1)
            environment[name] = value
        elif option not in FLAGS:
            sys.exit(f"fake systemd-run has no option {option}")
    if (properties.pop("User", None), properties.pop("Group", None)) != ("www-data", "www-data"):
        sys.exit("fake systemd-run runs a command only as www-data")
    try:
        environment.update(environment_file(properties.pop("EnvironmentFile")))
    except OSError as error:
        sys.exit(f"Failed to load environment files: {error}")
    working_directory = properties.pop("WorkingDirectory")
    if properties:
        sys.exit(f"fake systemd-run has no property {', '.join(properties)}")
    # --pipe gives the command the caller's standard streams, and --wait exits with its status.
    sys.exit(subprocess.run(arguments, cwd=working_directory, env=environment, check=False).returncode)


if __name__ == "__main__":
    main(sys.argv[1:])
