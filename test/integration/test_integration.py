import pytest
import weaviate
import weaviate.classes.config as wvc

from test.temporary_collections import temporary_name
from weaviate_cli.errors import CLIError
from weaviate_cli.managers.collection_manager import CollectionManager
from weaviate_cli.managers.config_manager import ConfigManager


@pytest.fixture
def client() -> weaviate.WeaviateClient:
    config = ConfigManager()
    return config.get_client()


@pytest.fixture
def collection_manager(client: weaviate.WeaviateClient) -> CollectionManager:
    return CollectionManager(client)


def test_collection_lifecycle(collection_manager, create_temp_collection):
    name = create_temp_collection(
        "Lifecycle",
        {
            "vectorizer": "text2vec-contextionary",
            "invertedIndexConfig": {"indexTimestamps": True},
            "replicationConfig": {"factor": 1},
        },
    )
    assert collection_manager.client.collections.exists(name)
    collection_manager.update_collection(
        collection=name,
        description="Updated test collection",
        vector_index="hnsw_pq",
        training_limit=100000,
    )
    config = collection_manager.client.collections.get(name).config.get()
    assert config.description == "Updated test collection"


def test_multiple_collections(collection_manager, create_temp_collection):
    for purpose in ("Articles", "Books", "Music"):
        name = create_temp_collection(
            purpose,
            {
                "vectorIndexType": "flat",
                "vectorizer": "text2vec-contextionary",
                "shardingConfig": {"desiredCount": 2},
                "replicationConfig": {"factor": 1},
            },
        )
        assert collection_manager.client.collections.exists(name)


def test_shard_operations(collection_manager, create_temp_collection):
    name = create_temp_collection(
        "Shards",
        {
            "vectorizer": "none",
            "invertedIndexConfig": {"indexNullState": True},
            "shardingConfig": {"desiredCount": 3},
            "replicationConfig": {"factor": 1},
        },
    )
    col = collection_manager.client.collections.get(name)
    col.data.insert_many([{"title": f"Item {i}"} for i in range(10)])
    assert len(col.config.get_shards()) == 3
    objects = col.with_consistency_level(wvc.ConsistencyLevel.ONE).query.fetch_objects(
        limit=10
    )
    assert len(objects.objects) == 10


def test_error_handling(collection_manager, create_temp_collection):
    schema = {"vectorizer": "text2vec-transformers", "replicationConfig": {"factor": 1}}
    name = create_temp_collection("Duplicate", schema)
    with pytest.raises(CLIError) as duplicate:
        collection_manager.create_collection({**schema, "class": name})
    assert duplicate.value.code == "COLLECTION_EXISTS"

    missing = temporary_name("Missing")
    with pytest.raises(CLIError) as not_found:
        collection_manager.update_collection(
            collection=missing, description="Updated description"
        )
    assert not_found.value.code == "COLLECTION_NOT_FOUND"
