#!/usr/bin/env python-real
"""Fiducial registration with variable-radius Gaussian radial basis functions.

Computes a dense displacement field from pairs of fixed and moving landmarks.
Each landmark may have its own RBF radius.  The logic follows plastimatch's
landmark warp (https://gitlab.com/plastimatch/plastimatch) with the
per-landmark radius modification; this is a Python port of the former C++ CLI
of the same name (numpy for the math, SimpleITK for image I/O).

Called by 3D Slicer as a scripted CLI (see FiducialRegistrationVariableRBF.xml).
"""

import math
import os
import sys
import types

import numpy as np


# ---------------------------------------------------------------------------
# Math (port of BSplineRBFFindCoeffs / RBFGaussUpdateVectorField)
# ---------------------------------------------------------------------------

def findCoefficients(fixed, moving, radius, stiffness):
    """Solve for one 3-vector coefficient per landmark.

    fixed, moving: (N, 3) float arrays; radius: (N,) per-landmark RBF radius.
    Returns coeff: (N, 3).
    """
    fixed = np.asarray(fixed, float)
    moving = np.asarray(moving, float)
    radius = np.asarray(radius, float)
    n = len(fixed)
    meanRadius = radius.mean()

    # K[k, i] = rbf(center = fixed[k], at fixed[i], radius[k])
    dist = np.linalg.norm(fixed[:, None, :] - fixed[None, :, :], axis=-1)
    K = np.exp(-(dist / radius[:, None]) ** 2)

    # right-hand side: b_i = - sum_j rbf(fixed_i, fixed_j, radius_j) * (fixed_j - moving_j)
    b = -(K.T @ (fixed - moving))

    # system matrix: A_ij = sum_k rbf(fixed_k, fixed_i, radius_k) * rbf(fixed_k, fixed_j, radius_k)
    A = K.T @ K

    # regularization
    prefactor = math.sqrt(math.pi / 2.0) ** 3 / meanRadius
    r2 = dist ** 2 / (radius[:, None] * radius[None, :])
    reg = prefactor * np.exp(-r2 / 2.0) * (-10.0 + (r2 - 5.0) ** 2)
    np.fill_diagonal(reg, prefactor * 15.0)
    A = A + reg * stiffness

    # SVD solve with absolute singular-value cutoff 1e-6 (as vnl_svd(A, 1e-6))
    U, s, Vt = np.linalg.svd(A)
    sInv = np.where(s > 1e-6, 1.0 / np.where(s > 1e-6, s, 1.0), 0.0)
    coeff = Vt.T @ (sInv[:, None] * (U.T @ b))
    return coeff.reshape(n, 3)


def accumulateField(field, origin, spacing, direction, fixed, coeff, radius, cutoffRadii=4.0):
    """Add sum_k coeff_k * rbf(fixed_k, x, radius_k) to field (shape z,y,x,3).

    Each Gaussian is evaluated only inside a box of +-cutoffRadii*radius around
    its center (exp(-16) ~ 1e-7, so the truncation error is negligible).
    """
    size = np.array(field.shape[:3][::-1])            # (x, y, z) sizes
    D = np.asarray(direction, float).reshape(3, 3)    # physical = origin + D @ (spacing * index)
    M = D * spacing[None, :]                           # index -> physical (without origin)
    Minv = np.linalg.inv(M)
    for k in range(len(fixed)):
        center = np.asarray(fixed[k], float)
        R = cutoffRadii * radius[k]
        centerIndex = Minv @ (center - origin)
        halfWidth = R * np.abs(Minv).sum(axis=1)       # index-space bounding box of the physical cube
        lo = np.maximum(np.floor(centerIndex - halfWidth).astype(int), 0)
        hi = np.minimum(np.ceil(centerIndex + halfWidth).astype(int) + 1, size)
        if np.any(hi <= lo):
            continue
        ix, iy, iz = [np.arange(lo[a], hi[a], dtype=float) for a in range(3)]
        # physical coordinates of the box (separable: p = origin + M[:,0]*ix + M[:,1]*iy + M[:,2]*iz)
        px = origin[0] + M[0, 0] * ix[:, None, None] + M[0, 1] * iy[None, :, None] + M[0, 2] * iz[None, None, :]
        py = origin[1] + M[1, 0] * ix[:, None, None] + M[1, 1] * iy[None, :, None] + M[1, 2] * iz[None, None, :]
        pz = origin[2] + M[2, 0] * ix[:, None, None] + M[2, 1] * iy[None, :, None] + M[2, 2] * iz[None, None, :]
        d2 = (px - center[0]) ** 2 + (py - center[1]) ** 2 + (pz - center[2]) ** 2
        w = np.exp(-d2 / (radius[k] ** 2)).astype(np.float32)      # shape (x, y, z)
        w = np.transpose(w, (2, 1, 0))                               # -> (z, y, x)
        box = field[lo[2]:hi[2], lo[1]:hi[1], lo[0]:hi[0], :]
        box += w[..., None] * coeff[k].astype(np.float32)[None, None, None, :]


def computeDisplacementField(referenceImage, fixed, moving, radius, stiffness):
    """Return a SimpleITK vector-float image on referenceImage's grid."""
    import SimpleITK as sitk

    size = np.array(referenceImage.GetSize())
    origin = np.array(referenceImage.GetOrigin(), float)
    spacing = np.array(referenceImage.GetSpacing(), float)
    direction = np.array(referenceImage.GetDirection(), float)

    coeff = findCoefficients(fixed, moving, radius, stiffness)
    field = np.zeros((size[2], size[1], size[0], 3), np.float32)
    accumulateField(field, origin, spacing, direction, np.asarray(fixed, float), coeff, np.asarray(radius, float))

    output = sitk.GetImageFromArray(field, isVector=True)
    output.SetOrigin(tuple(origin))
    output.SetSpacing(tuple(spacing))
    output.SetDirection(tuple(direction))
    return output


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def parsePoints(values):
    """Flatten repeated '--flag x,y,z' values (or 'x,y,z,x,y,z') into an (N, 3) array."""
    if not values:
        return np.zeros((0, 3))
    flat = []
    for v in values:
        flat.extend(float(t) for t in v.replace(";", ",").split(",") if t.strip() != "")
    if len(flat) % 3 != 0:
        raise ValueError("fiducial coordinates must come in x,y,z triplets")
    return np.array(flat, float).reshape(-1, 3)


def parseFloatVector(value):
    return [float(t) for t in str(value).split(",") if t.strip() != ""]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--xml" in argv:
        with open(os.path.splitext(os.path.abspath(__file__))[0] + ".xml") as f:
            sys.stdout.write(f.read())
        return 0

    # Hand-rolled parsing: argparse would reject point values such as "-13,-11,-5"
    # (they look like option flags).  Slicer emits "--flag value" (or "--flag=value").
    flags = {"--fixedfiducials": "fixedFiducials", "--movingfiducials": "movingFiducials",
             "--rbfradius": "RBFRadius", "--outputdisplacementfield": "outputDisplacementField",
             "--stiffness": "stiffness"}
    args = {"fixedFiducials": [], "movingFiducials": [], "RBFRadius": "50.0",
            "outputDisplacementField": "", "stiffness": 0.0, "referenceVolume": ""}
    unknown = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in ("-h", "--help"):
            sys.stdout.write("usage: FiducialRegistrationVariableRBF.py referenceVolume --fixedFiducials x,y,z ... "
                             "--movingFiducials x,y,z ... [--rbfradius r[,r...]] [--stiffness s] "
                             "--outputDisplacementField field.nrrd\n")
            return 0
        if tok.startswith("--"):
            name, eq, value = tok.partition("=")
            key = flags.get(name.lower())
            if key is None:
                unknown.append(tok)
                i += 1
                continue
            if not eq:
                if i + 1 >= len(argv):
                    sys.stderr.write("missing value for %s\n" % tok)
                    return 1
                value = argv[i + 1]
                i += 1
            if isinstance(args[key], list):
                args[key].append(value)
            elif key == "stiffness":
                args[key] = float(value)
            else:
                args[key] = value
        elif not args["referenceVolume"]:
            args["referenceVolume"] = tok
        else:
            unknown.append(tok)
        i += 1
    if unknown:
        sys.stderr.write("FiducialRegistrationVariableRBF: ignoring arguments %s\n" % " ".join(unknown))
    if not args["referenceVolume"]:
        sys.stderr.write("A reference volume must be specified\n")
        return 1

    args = types.SimpleNamespace(**args)

    fixed = parsePoints(args.fixedFiducials)
    moving = parsePoints(args.movingFiducials)
    if len(fixed) == 0 or len(moving) == 0 or len(fixed) != len(moving):
        sys.stderr.write("Fixed and moving landmark lists must be of the same size and contain at least one point\n")
        return 1
    if not args.outputDisplacementField:
        sys.stderr.write("An output transform must be specified\n")
        return 1
    rbfRadius = parseFloatVector(args.RBFRadius)
    if len(rbfRadius) > 1 and len(rbfRadius) != len(fixed):
        sys.stderr.write("The number of RBF radius specified is more than one but does not match the number of fiducials.\n"
                         "Specify one RBF radius to use as a global parameter or multiple comma separated values corresponding to each fiducial.\n")
        return 1
    radius = np.full(len(fixed), rbfRadius[0]) if len(rbfRadius) == 1 else np.array(rbfRadius, float)

    import SimpleITK as sitk
    reader = sitk.ImageFileReader()
    reader.SetFileName(args.referenceVolume)
    reader.ReadImageInformation()
    # Only the geometry is needed; build an empty image with the reference grid.
    reference = sitk.Image(reader.GetSize(), sitk.sitkUInt8)
    reference.SetOrigin(reader.GetOrigin())
    reference.SetSpacing(reader.GetSpacing())
    reference.SetDirection(reader.GetDirection())

    output = computeDisplacementField(reference, fixed, moving, radius, args.stiffness)
    sitk.WriteImage(output, args.outputDisplacementField)
    return 0


if __name__ == "__main__":
    sys.exit(main())
