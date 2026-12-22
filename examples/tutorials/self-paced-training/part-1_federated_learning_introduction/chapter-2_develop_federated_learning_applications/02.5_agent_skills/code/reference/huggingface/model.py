# Copyright (c) 2026, NVIDIA CORPORATION.  All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Use the same tiny public checkpoint on the server and at both sites."""

import os
from pathlib import Path

from huggingface_hub import hf_hub_download
from transformers import AutoModelForSequenceClassification

MODEL_NAME = "hf-internal-testing/tiny-random-distilbert"
REVISION = "2ef615d573271690c9822df720b8024148d6715a"


def checkpoint_dir():
    offline = any(
        os.getenv(name, "").strip().upper() in {"1", "ON", "YES", "TRUE"}
        for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")
    )
    # A pinned commit lets the Hub reuse each cached file without a network lookup.
    for name in (
        "config.json",
        "pytorch_model.bin",
        "tokenizer.json",
        "tokenizer_config.json",
        "vocab.txt",
        "special_tokens_map.json",
    ):
        path = hf_hub_download(MODEL_NAME, name, revision=REVISION, token=False, local_files_only=offline)
    return Path(path).parent


class TextClassifier:
    def __new__(cls):
        # Return the Transformers model directly so its parameter names are unchanged.
        return AutoModelForSequenceClassification.from_pretrained(checkpoint_dir(), num_labels=2)
