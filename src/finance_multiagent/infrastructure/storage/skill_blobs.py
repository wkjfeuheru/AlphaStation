"""Published skill bytes using the existing bucket URI convention."""
from .objects import object_store, bucket_name

def read_blob(uri, path):
    prefix = uri.removeprefix("s3://" + bucket_name() + "/")
    response = object_store().get_object(bucket_name(), prefix + path)
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()
