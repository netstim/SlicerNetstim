"""Tests for the FiducialRegistrationVariableRBF scripted CLI.

Runs the CLI logic in-process on synthetic reference grids:
  * output geometry matches the reference image,
  * at stiffness 0 the field at every fixed landmark equals moving - fixed,
  * an oblique-direction grid gives the same result as sampling the analytic field,
  * a 1 mm MNI-sized grid with 20 landmarks finishes quickly,
  * the command-line entry point round-trips through files.
"""

import os
import sys
import tempfile
import time
import unittest

import numpy as np

_here = os.path.dirname(os.path.abspath(__file__))
_moduleDir = os.path.abspath(os.path.join(_here, "..", ".."))
sys.path.insert(0, _moduleDir)
import FiducialRegistrationVariableRBF as frv  # noqa: E402


def makeReference(size, spacing, origin=(0.0, 0.0, 0.0), direction=None):
    import SimpleITK as sitk
    image = sitk.Image([int(s) for s in size], sitk.sitkUInt8)
    image.SetSpacing([float(s) for s in spacing])
    image.SetOrigin([float(o) for o in origin])
    if direction is not None:
        image.SetDirection([float(d) for d in np.asarray(direction).ravel()])
    return image


def analyticField(points, fixed, coeff, radius):
    points = np.asarray(points, float)
    out = np.zeros((len(points), 3))
    for k in range(len(fixed)):
        w = np.exp(-(np.linalg.norm(points - fixed[k], axis=1) / radius[k]) ** 2)
        out += w[:, None] * coeff[k][None, :]
    return out


class FiducialRegistrationVariableRBFTest(unittest.TestCase):

    def setUp(self):
        rng = np.random.default_rng(1234)
        self.fixed = rng.uniform(10, 50, (6, 3))
        self.moving = self.fixed + rng.normal(0, 1.5, (6, 3))
        self.radius = np.array([8.0, 8.0, 10.0, 12.0, 8.0, 15.0])

    def sampleField(self, image, points):
        import SimpleITK as sitk
        arr = sitk.GetArrayFromImage(image)  # (z, y, x, 3)
        out = []
        for p in points:
            idx = image.TransformPhysicalPointToIndex([float(v) for v in p])
            out.append(arr[idx[2], idx[1], idx[0]])
        return np.array(out)

    def test_geometry_matches_reference(self):
        ref = makeReference((20, 30, 40), (1.5, 2.0, 2.5), origin=(-3.0, 4.0, 5.0))
        out = frv.computeDisplacementField(ref, self.fixed, self.moving, self.radius, 0.0)
        self.assertEqual(out.GetSize(), ref.GetSize())
        np.testing.assert_allclose(out.GetSpacing(), ref.GetSpacing())
        np.testing.assert_allclose(out.GetOrigin(), ref.GetOrigin())
        np.testing.assert_allclose(out.GetDirection(), ref.GetDirection())
        self.assertEqual(out.GetNumberOfComponentsPerPixel(), 3)

    def test_landmarks_interpolated_at_zero_stiffness(self):
        # With a single global radius the original (plastimatch-derived) system is the
        # normal equations of exact interpolation, so the field reproduces the landmark
        # displacements.  With per-landmark radii the C++ code solved an approximate
        # system (radius of the evaluation point rather than of the center), which this
        # port reproduces faithfully, so only the uniform-radius case is exact.
        radius = np.full(len(self.fixed), 10.0)
        coeff = frv.findCoefficients(self.fixed, self.moving, radius, 0.0)
        atFixed = analyticField(self.fixed, self.fixed, coeff, radius)
        np.testing.assert_allclose(atFixed, self.moving - self.fixed, atol=1e-6)

    def test_voxel_field_matches_analytic(self):
        # grid snapped so that landmarks fall exactly on voxel centers
        fixed = np.round(self.fixed)
        ref = makeReference((70, 70, 70), (1.0, 1.0, 1.0))
        out = frv.computeDisplacementField(ref, fixed, self.moving, self.radius, 0.0)
        coeff = frv.findCoefficients(fixed, self.moving, self.radius, 0.0)
        probes = np.vstack([fixed, fixed + np.array([3.0, -2.0, 1.0]), [[1.0, 1.0, 1.0]]])
        expected = analyticField(probes, fixed, coeff, self.radius)
        np.testing.assert_allclose(self.sampleField(out, probes), expected, atol=2e-5)

    def test_oblique_direction(self):
        th = np.deg2rad(20.0)
        direction = np.array([[np.cos(th), -np.sin(th), 0], [np.sin(th), np.cos(th), 0], [0, 0, 1]])
        ref = makeReference((60, 60, 60), (1.0, 1.0, 1.0), origin=(-10.0, 5.0, -5.0), direction=direction)
        # landmarks on voxel centers well inside the rotated grid
        rng = np.random.default_rng(5)
        fixed = np.array([ref.TransformIndexToPhysicalPoint([int(i) for i in idx])
                          for idx in rng.integers(12, 48, (6, 3))])
        moving = fixed + rng.normal(0, 1.5, fixed.shape)
        out = frv.computeDisplacementField(ref, fixed, moving, self.radius, 0.3)
        coeff = frv.findCoefficients(fixed, moving, self.radius, 0.3)
        np.testing.assert_allclose(self.sampleField(out, fixed), analyticField(fixed, fixed, coeff, self.radius), atol=2e-5)

    def test_mni_sized_grid_is_fast(self):
        rng = np.random.default_rng(7)
        fixed = rng.uniform(-60, 60, (20, 3))
        moving = fixed + rng.normal(0, 2, (20, 3))
        radius = np.full(20, 30.0)
        ref = makeReference((193, 229, 193), (1.0, 1.0, 1.0), origin=(-96.0, -132.0, -78.0))
        t0 = time.time()
        frv.computeDisplacementField(ref, fixed, moving, radius, 0.1)
        self.assertLess(time.time() - t0, 10.0)

    def test_command_line_round_trip(self):
        import SimpleITK as sitk
        with tempfile.TemporaryDirectory() as d:
            refPath = os.path.join(d, "ref.nrrd")
            outPath = os.path.join(d, "field.nrrd")
            sitk.WriteImage(makeReference((40, 40, 40), (1.5, 1.5, 1.5), origin=(-60.0, -60.0, -60.0)), refPath)
            # negative (LPS) coordinates must not be mistaken for option flags
            fixed = self.fixed[:3] - 40.0
            moving = self.moving[:3] - 40.0
            argv = [refPath, "--outputDisplacementField", outPath, "--rbfradius", "10", "--stiffness", "0"]
            for p in fixed:
                argv += ["--fixedFiducials", "%g,%g,%g" % tuple(p)]
            for p in moving:
                argv += ["--movingFiducials=%g,%g,%g" % tuple(p)]
            self.assertEqual(frv.main(argv), 0)
            out = sitk.ReadImage(outPath)
            self.assertEqual(out.GetSize(), (40, 40, 40))
            self.assertEqual(out.GetNumberOfComponentsPerPixel(), 3)
            # Slicer SEM flags with separate values before referenceVolume must not be misread as referenceVolume
            argvWithSemFlags = ["--processinformationaddress", "0x1234", "--returnparameterfile",
                                os.path.join(d, "ret.txt")] + argv
            self.assertEqual(frv.main(argvWithSemFlags), 0)
            # mismatched counts, missing output, and invalid radii are rejected
            self.assertEqual(frv.main([refPath, "--outputDisplacementField", outPath, "--fixedFiducials", "1,2,3"]), 1)
            self.assertEqual(frv.main([refPath, "--fixedFiducials", "1,2,3", "--movingFiducials", "1,2,4"]), 1)
            self.assertEqual(frv.main([refPath, "--outputDisplacementField", outPath, "--rbfradius", "1,2",
                                       "--fixedFiducials", "1,2,3", "--movingFiducials", "1,2,4"]), 1)
            self.assertEqual(frv.main([refPath, "--outputDisplacementField", outPath, "--rbfradius", "",
                                       "--fixedFiducials", "1,2,3", "--movingFiducials", "1,2,4"]), 1)
            self.assertEqual(frv.main([refPath, "--outputDisplacementField", outPath, "--rbfradius", "0",
                                       "--fixedFiducials", "1,2,3", "--movingFiducials", "1,2,4"]), 1)


if __name__ == "__main__":
    unittest.main()
