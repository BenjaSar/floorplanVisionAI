floor_plan_vision/
├── config/
│   └── config.py
├── preprocessing/
│   ├── __init__.py
│   ├── pdf_processor.py
│   ├── annotation_processor.py
│   └── tiling.py
├── detection/
│   ├── __init__.py
│   ├── room_detector.py
│   ├── symbol_detector.py
│   └── models.py
├── refinement/
│   ├── __init__.py
│   ├── sam_refiner.py
│   ├── merger.py
│   └── strategies.py
├── validation/
│   ├── __init__.py
│   ├── validator.py
│   ├── checks.py
│   └── metrics.py
├── association/
│   ├── __init__.py
│   └── spatial_association.py
├── orchestration/
│   ├── __init__.py
│   └── pipeline.py
├── utils/
│   ├── __init__.py
│   ├── geometry.py
│   ├── visualization.py
│   └── logging_utils.py
├── main.py
├── requirements.txt
└── README.md