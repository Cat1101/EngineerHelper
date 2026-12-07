import math
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn


HEIGHT = 28
WIDTHS = {"dimension": 144, "requirement": 704}


def crop_line(image, box, rotation=0, *, padding=2):
    left, top, right, bottom = box
    crop = image[
        max(0, math.floor(top) - padding) : min(
            image.shape[0], math.ceil(bottom) + padding
        ),
        max(0, math.floor(left) - padding) : min(
            image.shape[1], math.ceil(right) + padding
        ),
    ]
    if rotation == 90:
        return cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE)
    if rotation == -90:
        return cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE)
    if rotation == 180:
        return cv2.rotate(crop, cv2.ROTATE_180)
    return crop


def prepare_line(crop, width):
    canvas = np.full((HEIGHT, width), 236, dtype=np.uint8)
    if not crop.size:
        return canvas
    if crop.ndim == 3:
        crop = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    if crop.shape[0] > 4 and crop.shape[1] > 4:
        background = cv2.GaussianBlur(crop, (0, 0), 3.0)
        crop = cv2.divide(crop, background, scale=232)
    content_height = HEIGHT - 4
    content_width = min(
        width - 4, round(content_height * crop.shape[1] / crop.shape[0])
    )
    content_width = max(content_width, 1)
    resized = cv2.resize(
        crop, (content_width, content_height), interpolation=cv2.INTER_CUBIC
    )
    canvas[2:-2, 2 : 2 + content_width] = resized
    return canvas


class LineNetwork(nn.Module):
    def __init__(self, classes, kind="dimension"):
        super().__init__()
        self.sequence = kind == "dimension"
        self.encoder = nn.Sequential(
            nn.Conv2d(1, 16, 3, padding=1),
            nn.BatchNorm2d(16),
            nn.ReLU(),
            nn.MaxPool2d(2),
            nn.Conv2d(16, 32, 3, padding=1),
            nn.BatchNorm2d(32),
            nn.ReLU(),
            nn.MaxPool2d((2, 1 if self.sequence else 2)),
            nn.Conv2d(32, 48, 3, padding=1),
            nn.BatchNorm2d(48),
            nn.ReLU(),
            nn.MaxPool2d((2, 1)),
            nn.Conv2d(48, 48, 3, padding=1),
            nn.BatchNorm2d(48),
            nn.ReLU(),
            nn.AdaptiveAvgPool2d((2, None)),
        )
        if self.sequence:
            self.context = nn.GRU(96, 72, batch_first=True, bidirectional=True)
            self.head = nn.Linear(144, classes)
        else:
            layers = []
            channels = 96
            for dilation in (1, 2, 4, 8, 1):
                layers.extend(
                    (
                        nn.Conv1d(
                            channels,
                            128,
                            3,
                            padding=dilation,
                            dilation=dilation,
                        ),
                        nn.BatchNorm1d(128),
                        nn.ReLU(),
                    )
                )
                channels = 128
            self.context = nn.Sequential(*layers)
            self.head = nn.Conv1d(128, classes, 1)

    def forward(self, gray):
        encoded = self.encoder((255.0 - gray[:, None].float()) / 255.0)
        features = encoded.flatten(1, 2)
        if self.sequence:
            output, _ = self.context(features.transpose(1, 2))
            return self.head(output)
        return self.head(self.context(features)).transpose(1, 2)


def decode(logits, alphabet):
    probability, ids = logits.softmax(-1).max(dim=-1)
    results = []
    for row_ids, row_scores in zip(ids.tolist(), probability.tolist()):
        previous = 0
        text = []
        confidence = []
        for index, score in zip(row_ids, row_scores):
            if index != previous and index:
                text.append(alphabet[index - 1])
                confidence.append(score)
            previous = index
        results.append(
            ("".join(text), sum(confidence) / max(1, len(confidence)))
        )
    return results


class LineRecognizer:
    def __init__(self, directory, device="cpu"):
        self.device = torch.device(device)
        self.models = {}
        for kind in WIDTHS:
            path = Path(directory) / f"{kind}.pt"
            checkpoint = torch.load(
                path, map_location=self.device, weights_only=True
            )
            model = LineNetwork(len(checkpoint["alphabet"]) + 1, kind).to(
                self.device
            )
            model.load_state_dict(checkpoint["parameters"])
            self.models[kind] = (model.eval(), checkpoint["alphabet"])

    @torch.inference_mode()
    def read(self, kind, crops):
        if not crops:
            return []
        model, alphabet = self.models[kind]
        data = np.stack([prepare_line(crop, WIDTHS[kind]) for crop in crops])
        gray = torch.from_numpy(data).to(self.device)
        return decode(model(gray).cpu(), alphabet)
