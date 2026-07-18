from edw_generator import build_warehouse_model

sample = {
    "entities": [
        {
            "canonical_name": "Customer",
            "primary_key": "customer_id",
            "source_tables": ["customers"],
            "attributes": [
                {
                    "name": "customer_id",
                    "canonical_type": "integer",
                    "nullable": False
                },
                {
                    "name": "name",
                    "canonical_type": "text",
                    "nullable": False
                },
                {
                    "name": "email",
                    "canonical_type": "text",
                    "nullable": True
                }
            ]
        }
    ],
    "relationships": []
}

warehouse = build_warehouse_model(sample)

print(warehouse)