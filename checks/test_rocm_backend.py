import unittest
from types import SimpleNamespace
from freevideo_engine.backends import get_backend
from freevideo_engine.hardware import Hardware


class ROCmTests(unittest.TestCase):
    def test_amd_capability_does_not_select_blackwell(self):
        hardware = Hardware('AMD Radeon RX 9060 XT', (12, 0), 16 << 30, 8 << 30,
                            32 << 30, 16 << 30, hip_version='7.0', gpu_arch='gfx1200:sramecc-')
        self.assertEqual(hardware.architecture, 'gfx1200')
        self.assertFalse(hardware.cuda_compatibility()['admitted'])
        self.assertIsNone(hardware.cuda_compatibility()['linear_compute'])
        self.assertEqual(Hardware.from_dict(hardware.to_dict()), hardware)

    def test_nvidia_detection_unchanged(self):
        hardware = Hardware('RTX 5090', (12, 0), 32 << 30, 24 << 30, 64 << 30, 32 << 30)
        self.assertEqual(hardware.architecture, 'blackwell-rtx')
        self.assertEqual(hardware.cuda_compatibility()['linear_compute'], 'native-fp8')
        self.assertEqual(Hardware.from_dict(hardware.to_dict()), hardware)

    def test_rocm_availability_requires_hip(self):
        for hip, expected in [(None, False), ('7.0', True)]:
            torch = SimpleNamespace(version=SimpleNamespace(hip=hip),
                                    cuda=SimpleNamespace(is_available=lambda: True))
            self.assertEqual(get_backend('rocm', torch_module=torch).is_available(), expected)

    def test_unsupported_policies_fail_before_importing_kernels(self):
        backend = get_backend('rocm')
        for precision, policy in [('fp8', 'native-fp8'), ('int8', 'int8'), ('bf16', 'native-fp8')]:
            with self.assertRaises(ValueError):
                backend.prepare_linears(None, {'precision': precision}, policy, 'auto')
        self.assertIsNone(backend.prepare_linears(None, {'precision': 'bf16'}, 'bf16', 'auto'))
        with self.assertRaises(ValueError):
            backend.attention_kernels('cudnn', 'torch-flash')
        with self.assertRaises(ValueError):
            backend.attention_kernels('torch-flash', 'torch-flash', window_varlen=True)
        with self.assertRaises(NotImplementedError):
            backend.install_chunked_ff(None, 128)

    def test_weight_only_policy_installs_portable_linears(self):
        import sys
        from unittest.mock import Mock, patch
        install = Mock()
        model = object()
        spec = {'projection': {'weight_shape': [16, 16]}}
        with patch.dict(sys.modules, {'freevideo_engine.fp8': SimpleNamespace(install_cached_linears=install)}):
            get_backend('rocm').prepare_linears(model, {'precision': 'fp8', 'linears': spec},
                                               'bf16-weight-only', 'auto')
        install.assert_called_once_with(model, spec, weight_only=True)


if __name__ == '__main__':
    unittest.main()
