from migration_runner import MIGRATIONS


def test_migrations_are_unique_and_ordered():
    versions = [version for version, _ in MIGRATIONS]
    assert len(versions) == len(set(versions))
    assert versions == sorted(versions)
