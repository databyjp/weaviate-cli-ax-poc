import semver


def older_than_version(client, minimum_version):
    client_version = client.get_meta()["version"]
    if "-" in client_version:
        client_version = client_version.split("-")[0]
    return is_version_older_than(client_version, minimum_version)


def is_version_older_than(version, check_version):
    return (
        semver.Version.compare(
            semver.Version.parse(version), semver.Version.parse(check_version)
        )
        < 0
    )
