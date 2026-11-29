import unittest
from zefm.editor.command_registry import Registry
class TestRegistry(unittest.TestCase):
 def test_menu_and_key_share_handler(self):
  r=Registry(); calls=[]
  r.bind("Cut",lambda:calls.append("cut"))
  r.invoke("Cut");r.key("Ctrl+X")
  self.assertEqual(calls,["cut","cut"])
 def test_pending_is_explicit(self):
  with self.assertRaises(NotImplementedError): Registry().invoke("Open")

 
 def test_document_menu_grouping_preserves_all_commands(self):
  from zefm.editor.command_registry import grouped_editor_menus
  from zefm.editor.shortcut_config import load_menus
  original=load_menus()
  grouped=grouped_editor_menus(original)
  before=[c for items in original.values() for c in items]
  after=[c for items in grouped.values() for c in items]
  self.assertCountEqual(before,after)
  self.assertEqual(len(after),len({c.label for c in after}))
  expected={
   "Python": {"Trace","Run Script"},
   "JSON": {"Go to Record","Next Record","Previous Record"},
   "Markdown": {"Preview Document","Export Document PDF","Markup Document Outline",
                "Next Markup Heading","Previous Markup Heading"},
   "LaTeX": {"Compile","LaTeX Document Outline"},
  }
  for group, labels in expected.items():
   self.assertTrue(labels.issubset({c.label for c in grouped[group]}))
  self.assertEqual(next(c.shortcut for c in grouped["LaTeX"] if c.label=="Compile"),"F4")
  self.assertIn("Go to Line",{c.label for c in grouped["Edit"]})
  self.assertIn("Shell",{c.label for c in grouped["Run"]})
