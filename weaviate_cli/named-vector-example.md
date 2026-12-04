## Create and read back a named vector

Save this native REST collection definition as `articles.json`. It creates a fresh
collection using the `text2vec-transformers` module from `local template`. The
`body_vector` vector uses the `body` property and does not prepend the collection
name. This example does not establish encoder compatibility with existing vectors;
see the model guidance next to the sidecar image in the template.

```json
{
  "class": "Articles",
  "properties": [{"name": "body", "dataType": ["text"]}],
  "vectorConfig": {
    "body_vector": {
      "vectorizer": {
        "text2vec-transformers": {
          "properties": ["body"],
          "vectorizeClassName": false,
          "poolingStrategy": "masked_mean"
        }
      }
    }
  }
}
```

Validate locally first. Then, from an app container on the same isolated Docker
network, preview against the Weaviate service's REST and gRPC endpoints. See
`weaviatectl guide local` for the Compose setup. The plaintext endpoints below
are for a trusted development network without credentials; for an authenticated
cluster use its TLS endpoints for both transports and configure credentials
separately. Put both target flags **before** `collection`.

```bash
weaviatectl collection create --from-file articles.json --validate
weaviatectl --url http://weaviate:8080 --grpc-url weaviate:50051 collection create --from-file articles.json --dry-run
```

Validation does not contact Weaviate; the dry-run reads live state without
creating a collection. If the preview identifies the intended cluster and you
intend to create the collection, apply and then inspect the stored definition:

```bash
weaviatectl --url http://weaviate:8080 --grpc-url weaviate:50051 collection create --from-file articles.json
weaviatectl --url http://weaviate:8080 --grpc-url weaviate:50051 collection get Articles --no-json
```

Check that `vectorConfig.body_vector` names `text2vec-transformers` and uses
`body`. The server may include additional defaults in the returned definition.

Alternatively, with `weaviate-client==4.25.0` and a client connected to the
intended cluster, this typed SDK call submits the equivalent definition. Use
it **instead of**, not after, the CLI create command:

```python
from weaviate.classes.config import Configure, DataType, Property

client.collections.create(
    name="Articles",
    properties=[Property(name="body", data_type=DataType.TEXT)],
    vector_config=Configure.Vectors.text2vec_transformers(
        name="body_vector",
        source_properties=["body"],
        vectorize_collection_name=False,
        pooling_strategy="masked_mean",
    ),
)
```
