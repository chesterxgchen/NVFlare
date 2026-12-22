# Copyright (c) 2024, NVIDIA CORPORATION.  All rights reserved.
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

import argparse
import os

import filelock
import torch
import torchvision
import torchvision.transforms as transforms
from model import LitNet
from pytorch_lightning import LightningDataModule, Trainer, seed_everything
from torch.utils.data import DataLoader, Subset, random_split

seed_everything(7)


DATASET_PATH = "/tmp/nvflare/data/cifar10"
BATCH_SIZE = 4

transform = transforms.Compose([transforms.ToTensor(), transforms.Normalize((0.5, 0.5, 0.5), (0.5, 0.5, 0.5))])


class CIFAR10DataModule(LightningDataModule):
    def __init__(self, site_index, num_clients, data_dir: str = DATASET_PATH, batch_size: int = 64):
        super().__init__()
        self.site_index = site_index
        self.num_clients = num_clients
        self.data_dir = data_dir
        self.batch_size = batch_size

    def prepare_data(self):
        # Add file lock to prevent multiple simultaneous downloads
        os.makedirs(self.data_dir, exist_ok=True)
        lock_file = os.path.join(self.data_dir, "cifar10.lock")
        with filelock.FileLock(lock_file):
            torchvision.datasets.CIFAR10(root=self.data_dir, train=True, download=True, transform=transform)
            torchvision.datasets.CIFAR10(root=self.data_dir, train=False, download=True, transform=transform)

    def setup(self, stage: str):
        # Assign train/val datasets for use in dataloaders
        if stage == "fit" or stage == "validate":
            cifar_full = torchvision.datasets.CIFAR10(
                root=self.data_dir, train=True, download=False, transform=transform
            )
            local_data = Subset(cifar_full, range(self.site_index, len(cifar_full), self.num_clients))
            # Keep the first run short; increase this limit for a full experiment.
            local_data = Subset(local_data, range(min(1000, len(local_data))))
            self.cifar_train, self.cifar_val = random_split(
                local_data, [0.8, 0.2], generator=torch.Generator().manual_seed(7)
            )

        # Assign test dataset for use in dataloader(s)
        if stage == "test" or stage == "predict":
            self.cifar_test = torchvision.datasets.CIFAR10(
                root=self.data_dir, train=False, download=False, transform=transform
            )

    def train_dataloader(self):
        return DataLoader(self.cifar_train, batch_size=self.batch_size)

    def val_dataloader(self):
        return DataLoader(self.cifar_val, batch_size=self.batch_size)

    def test_dataloader(self):
        return DataLoader(self.cifar_test, batch_size=self.batch_size)

    def predict_dataloader(self):
        return DataLoader(self.cifar_test, batch_size=self.batch_size)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--num_clients", type=int, default=2)
    parser.add_argument("--site_index", type=int, default=0)
    args = parser.parse_args()
    model = LitNet()
    trainer = Trainer(max_epochs=1, devices=1, accelerator="cpu", enable_progress_bar=False, enable_checkpointing=False)

    data = CIFAR10DataModule(args.site_index, args.num_clients)
    trainer.validate(model, datamodule=data)
    trainer.fit(model, datamodule=data)


if __name__ == "__main__":
    main()
