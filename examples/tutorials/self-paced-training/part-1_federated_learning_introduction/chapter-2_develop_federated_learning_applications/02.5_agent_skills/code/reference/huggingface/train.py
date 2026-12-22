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

"""Train a Hugging Face text classifier on one site's example sentences."""

import argparse
import json
from pathlib import Path

import numpy as np
from datasets import Dataset
from model import TextClassifier, checkpoint_dir
from transformers import AutoTokenizer, Trainer, TrainingArguments


def metrics(prediction):
    logits, labels = prediction
    return {"accuracy": float((np.argmax(logits, axis=-1) == labels).mean())}


def load_data(path, tokenizer):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def tokenize(batch):
        return tokenizer(batch["text"], truncation=True, padding="max_length", max_length=32)

    return Dataset.from_list(rows).map(tokenize, batched=True)


def make_trainer(folder, output_dir):
    tokenizer = AutoTokenizer.from_pretrained(checkpoint_dir())
    args = TrainingArguments(
        output_dir=str(output_dir),
        num_train_epochs=1,
        per_device_train_batch_size=2,
        seed=7,
        use_cpu=True,
        report_to=[],
        disable_tqdm=True,
    )
    return Trainer(
        model=TextClassifier(),
        args=args,
        train_dataset=load_data(folder / "train.jsonl", tokenizer),
        eval_dataset=load_data(folder / "valid.jsonl", tokenizer),
        compute_metrics=metrics,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", default="site-1", choices=["site-1", "site-2"])
    args = parser.parse_args()
    folder = Path(__file__).resolve().parent / "data" / args.site
    trainer = make_trainer(folder, Path("outputs") / args.site)
    trainer.evaluate()
    trainer.train()


if __name__ == "__main__":
    main()
