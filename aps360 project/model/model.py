# APS360 Project - 3D U-Net for repairing and classifying Minecraft structures
# AI assistance (Claude) was used in writing this file.

import torch
import torch.nn as nn
import torch.nn.functional as F


def block(in_channels, out_channels):
    # Two 3x3x3 convolutions, each followed by BatchNorm and ReLU
    return nn.Sequential(
        nn.Conv3d(in_channels, out_channels, 3, padding=1, bias=False),
        nn.BatchNorm3d(out_channels),
        nn.ReLU(inplace=True),
        nn.Conv3d(out_channels, out_channels, 3, padding=1, bias=False),
        nn.BatchNorm3d(out_channels),
        nn.ReLU(inplace=True))


def single(in_channels, out_channels):
    # One 3x3x3 convolution followed by BatchNorm and ReLU
    return nn.Sequential(
        nn.Conv3d(in_channels, out_channels, 3, padding=1, bias=False),
        nn.BatchNorm3d(out_channels),
        nn.ReLU(inplace=True))


class StructureUNet(nn.Module):
    def __init__(self, vocab_size, n_classes=15, emb=8, c=(16, 32, 64, 128), hist=0):
        super(StructureUNet, self).__init__()
        self.name = "unet"
        c1, c2, c3, cb = c
        # optional extra input to the class head: the share of each block type (hist = layer width)
        if hist:
            self.hist = nn.Sequential(nn.Linear(vocab_size, hist), nn.ReLU())
        else:
            self.hist = None
        self.embed = nn.Embedding(vocab_size, emb)  # each block type becomes an 8-value vector

        # encoder
        self.enc1 = block(emb, c1)
        self.enc2 = block(c1, c2)
        self.enc3 = block(c2, c3)
        self.bottleneck = block(c3, cb)

        # whole-structure summary
        self.global4 = single(cb, cb)
        self.global5 = single(cb, cb)

        # decoder (input channels doubled by the skip connections)
        self.up3 = nn.ConvTranspose3d(2 * cb, c3, 2, stride=2)
        self.dec3 = block(2 * c3, c3)
        self.up2 = nn.ConvTranspose3d(c3, c2, 2, stride=2)
        self.dec2 = block(2 * c2, c2)
        self.up1 = nn.ConvTranspose3d(c2, c1, 2, stride=2)
        self.dec1 = block(2 * c1, c1)

        # repair head
        self.out = nn.Linear(c1, vocab_size)  # only applied at candidate positions
        self.gate = nn.Linear(c1, 2)  # weights of the "keep input block" bonus and the neighbour votes
        nn.init.zeros_(self.gate.weight)
        nn.init.constant_(self.gate.bias, 1.0)

        # classification head
        self.dropout = nn.Dropout(0.3)
        self.cls = nn.Linear(cb + 4 + hist, n_classes)

    def forward(self, ids, size_feats=None, hist=None):
        x = self.embed(ids).permute(0, 4, 1, 2, 3)  # (batch, emb, D, H, W)
        e1 = self.enc1(x)
        e2 = self.enc2(F.max_pool3d(e1, 2))
        e3 = self.enc3(F.max_pool3d(e2, 2))
        b = self.bottleneck(F.max_pool3d(e3, 2))

        # pool the bottleneck down to one 128-value summary and copy it back to every position
        gfeat = self.global4(F.max_pool3d(b, 2, ceil_mode=True))
        gfeat = self.global5(F.max_pool3d(gfeat, 2, ceil_mode=True))
        g = gfeat.mean(dim=(2, 3, 4))  # (batch, 128)
        b = torch.cat([b, g[:, :, None, None, None].expand_as(b)], 1)

        d3 = self.dec3(torch.cat([self.up3(b), e3], 1))
        d2 = self.dec2(torch.cat([self.up2(d3), e2], 1))
        d1 = self.dec1(torch.cat([self.up1(d2), e1], 1))

        if size_feats is None:
            size_feats = torch.zeros(ids.shape[0], 4, device=ids.device)
        parts = [g, size_feats]
        if self.hist is not None:
            if hist is None:
                hist = torch.zeros(ids.shape[0], self.hist[0].in_features, device=ids.device)
            parts.append(self.hist(hist))
        class_logits = self.cls(self.dropout(torch.cat(parts, 1)))
        return d1, class_logits

    def repair_logits(self, feats, idx, ids):
        # Block type logits at the candidate positions. The input block gets a learned bonus and
        # each of its 26 neighbours votes for its own type, so the network mostly learns what to change
        """
        Args:
            feats: decoder output from forward(), (batch, 16, D, H, W)
            idx: candidate positions, (N, 4) rows of (batch, x, y, z)
            ids: the input block ids, (batch, D, H, W)
        Returns:
            logits: (N, vocab_size)
        """
        f = feats[idx[:, 0], :, idx[:, 1], idx[:, 2], idx[:, 3]]
        logits = self.out(f)
        w = F.softplus(self.gate(f))

        # bonus for keeping the input block
        current = ids[idx[:, 0], idx[:, 1], idx[:, 2], idx[:, 3]]
        logits = logits.scatter_add(1, current[:, None], w[:, :1])

        # votes from the 26 neighbours (air does not vote)
        padded = F.pad(ids, (1, 1, 1, 1, 1, 1))
        offsets = torch.tensor([(a, b, c) for a in (-1, 0, 1) for b in (-1, 0, 1) for c in (-1, 0, 1)
                                if (a, b, c) != (0, 0, 0)], device=ids.device)
        xyz = idx[:, None, 1:] + 1 + offsets  # (N, 26, 3)
        neighbours = padded[idx[:, :1].expand(-1, 26), xyz[..., 0], xyz[..., 1], xyz[..., 2]]
        return logits.scatter_add(1, neighbours, w[:, 1:] * (neighbours > 0).float())
