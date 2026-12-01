"""使用虚构密钥验证本地配置读取与优先级，不读取真实凭据。"""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from credentials import get_api_key


class CredentialsTests(unittest.TestCase):
    def test_local_constant_and_environment_priority(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{},clear=True):
            path=Path(tmp)/'config.py'
            self.assertEqual(get_api_key(path),'')
            path.write_text('DASHSCOPE_API_KEY = "FAKE_LOCAL"',encoding='utf-8')
            self.assertEqual(get_api_key(path),'FAKE_LOCAL')
            os.environ['DASHSCOPE_API_KEY']='FAKE_ENV'
            self.assertEqual(get_api_key(path),'FAKE_ENV')

    def test_does_not_execute_configuration_or_echo_contents(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{},clear=True):
            path=Path(tmp)/'config.py';marker=Path(tmp)/'marker'
            path.write_text('raise RuntimeError("DO_NOT_ECHO")\nDASHSCOPE_API_KEY = "FAKE_LOCAL"',encoding='utf-8')
            self.assertEqual(get_api_key(path),'FAKE_LOCAL')
            self.assertFalse(marker.exists())
            path.write_text('DASHSCOPE_API_KEY = dangerous("DO_NOT_ECHO")',encoding='utf-8')
            with self.assertRaises(ValueError) as context:get_api_key(path)
            self.assertNotIn('DO_NOT_ECHO',str(context.exception))


if __name__=='__main__':unittest.main()
