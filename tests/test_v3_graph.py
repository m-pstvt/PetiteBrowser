from petite_browser.v3_graph import build_page_graph


def test_build_page_graph_preserves_relations_and_evidence():
    geometry = {
        "tag": "main",
        "sourceTag": "main",
        "state": "visible",
        "rect": [0, 0, 800, 1200],
        "children": [
            {
                "tag": "article",
                "sourceTag": "article",
                "label": "Coffee table",
                "state": "visible",
                "rect": [20, 30, 300, 240],
                "href": "https://example.test/product/1",
                "component": {"classes": ["card", "active"], "data": ["data-product-id"], "layout": "grid"},
                "children": [
                    {
                        "tag": "h2",
                        "sourceTag": "h2",
                        "contentText": "Coffee table",
                        "state": "visible",
                        "rect": [30, 40, 180, 30],
                        "ax_role": "heading",
                        "ax_name": "Coffee table",
                        "children": [],
                    },
                    {
                        "tag": "p",
                        "sourceTag": "p",
                        "text": "£120",
                        "state": "below_viewport",
                        "rect": [30, 90, 60, 20],
                        "children": [],
                    },
                ],
            }
        ],
    }

    graph = build_page_graph(geometry, max_nodes=100)
    assert graph.count == 4
    assert graph.roots == ["v1"]
    root = graph.get("v1")
    card = graph.get("v2")
    price = graph.get("v4")
    assert root and card and price
    assert card.dom_parent_id == "v1"
    assert card.layout_parent_id == "v1"
    assert card.children == ["v3", "v4"]
    assert card.clickable is True
    assert card.href.endswith("/1")
    assert card.component_classes == ("card", "active")
    assert "interaction" in card.evidence
    assert price.visibility == "OFFSCREEN"
    assert price.visibility_confidence > 0.9
    assert graph.to_dict()["nodes"][1]["accessibility"]["name"] == ""


def test_build_page_graph_bounds_node_count():
    children = [
        {
            "tag": "p",
            "sourceTag": "p",
            "text": f"item {index}",
            "state": "visible",
            "rect": [0, index * 20, 100, 20],
            "children": [],
        }
        for index in range(150)
    ]
    graph = build_page_graph(
        {"tag": "main", "sourceTag": "main", "state": "visible", "rect": [0, 0, 100, 3000], "children": children},
        max_nodes=100,
    )
    assert graph.count == 100
    assert graph.truncated is True



def test_build_page_graph_detects_layout_peer_collection_and_order():
    cards = []
    for index, x in enumerate((0, 220, 440), start=1):
        cards.append({
            "tag": "article",
            "sourceTag": "article",
            "state": "visible",
            "rect": [x, 20, 180, 160],
            "href": f"https://example.test/product/{index}",
            "component": {"classes": ["card"], "data": ["data-product"], "layout": "grid"},
            "children": [
                {
                    "tag": "h2",
                    "sourceTag": "h2",
                    "text": f"Product {index}",
                    "state": "visible",
                    "rect": [x + 10, 30, 120, 24],
                    "children": [],
                },
                {
                    "tag": "p",
                    "sourceTag": "p",
                    "text": "£20",
                    "state": "visible",
                    "rect": [x + 10, 70, 60, 20],
                    "children": [],
                },
            ],
        })
    graph = build_page_graph({
        "tag": "main",
        "sourceTag": "main",
        "state": "visible",
        "rect": [0, 0, 640, 300],
        "children": cards,
    })
    assert len(graph.collections) == 1
    collection = next(iter(graph.collections.values()))
    assert collection.kind == "horizontal_collection"
    assert collection.parent_id == "v1"
    assert len(collection.member_ids) == 3
    assert collection.confidence >= 0.58
    assert all(graph.get(node_id).collection_id == collection.id for node_id in collection.member_ids)
    assert [graph.get(node_id).reading_order for node_id in collection.member_ids] == [1, 4, 7]
    assert graph.get(collection.member_ids[0]).region_id == "main"
