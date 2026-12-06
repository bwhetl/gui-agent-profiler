import unittest
from workbench.timing_export import union,percentile,tables
class ExportTests(unittest.TestCase):
 def test_overlap_is_not_added_twice(self):
  self.assertEqual(union([{'start':0,'end':5},{'start':2,'end':7}]),7)
 def test_percentile(self):
  self.assertEqual(percentile([1,3],.5),2)
 def test_unclassified_combines_without_inventing_metrics(self):
  t=tables({'key':'dsh/unit-test','title':'test','events':[],'breakdown':{'步骤衔接':2,'运行中未细分':3},'activity':{'active_seconds':5}})
  self.assertEqual(t['耗时统计'][1][:3],['未细分耗时',5,1])
  self.assertEqual(len(t['模型请求明细']),1)
  self.assertNotIn('服务端指标增量',t)
