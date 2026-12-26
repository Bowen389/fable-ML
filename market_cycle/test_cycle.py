"""Run from the branch root with python -m unittest market_cycle.test_cycle -v."""
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd

from .signals import Rules, inputs, indicators, update_turn, basket
from .engine import replay, after, stats, Ticket
from .reports import write_report


class CycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=Path(__file__).resolve().parents[1]
        cls.today=pd.Timestamp('2026-12-26')
        cls.raw,cls.p,cls.f,cls.tail=inputs(cls.root,cls.today)
        cls.x=indicators(cls.raw)
        cls.j,cls.b,cls.fills,cls.orders=replay(cls.x,cls.p,cls.f)

    def test_temporary_bar_and_late_coverage(self):
        self.assertEqual(self.raw.index[-1],pd.Timestamp('2026-12-24'))
        self.assertAlmostEqual(self.raw.close.iloc[-1],738.70)
        self.assertEqual(len(self.raw),453)
        self.assertTrue(pd.isna(self.raw.loc['2026-12-13','breadth']))
        self.assertFalse(self.x.loc['2026-12-13','repair'])

    def test_pivot_uses_two_complete_right_bars(self):
        turns=[]
        for i in range(4):
            update_turn(turns,i,[7,8,9,8],[5,5,3,4])
        self.assertEqual(turns,[])
        update_turn(turns,4,[5,6,6,8,9],[4,5,3,4,7])
        self.assertEqual(turns,[('L',2,3)])
        self.assertEqual(self.x.loc['2026-12-17','c'],580.78)
        self.assertEqual(self.x.loc['2026-12-18','c'],641.60)
        self.assertAlmostEqual(self.x.ext.iloc[-1],777.81942)

    def test_prefix_replay(self):
        for d in ['2025-11-25','2026-06-11','2026-08-25','2026-12-06',
                  '2026-12-17','2026-12-18','2026-12-22']:
            raw=self.raw.loc[:d]
            x=indicators(raw)
            pd.testing.assert_frame_equal(x,self.x.loc[:d],check_freq=False)
            j,_,_,_=replay(x,self.p.loc[:d],self.f.loc[:d])
            pd.testing.assert_frame_equal(j,self.j.loc[:d],check_freq=False)

    def test_late_item_cannot_enter(self):
        i=self.x.index.get_loc(pd.Timestamp('2026-12-06'))
        picks=basket(self.x,self.p,self.f,i)
        changed=self.f.copy()
        changed.loc[self.x.index[i],picks[0]]=after(self.x.index[i],2)
        self.assertNotIn(picks[0],basket(self.x,self.p,changed,i))
        future=self.p.copy()
        future.iloc[i+1:]=999999
        self.assertEqual(picks,basket(self.x,future,self.f,i))

    def test_no_backdating_on_empty_start(self):
        j,b,l,_=replay(self.x,self.p,self.f,start=self.today)
        self.assertTrue((j.nav==100000).all() and b.empty and l.empty)
        self.assertIn('entry',b.columns)

    def test_lock_and_scheduled_sell(self):
        trade=self.orders[3]
        self.assertEqual(trade.sale,pd.Timestamp('2026-08-25'))
        self.assertEqual(trade.sold,pd.Timestamp('2026-08-31'))
        for o in self.orders:
            self.assertEqual((o.due-o.signal).days,1)
            if o.sold:
                self.assertGreaterEqual((o.sold-o.due).days,7)
                self.assertGreater(o.sold,o.sale)
        self.assertIsNone(self.orders[-1].sold)
        self.assertAlmostEqual(self.orders[-1].guard(),694.378)

    def test_protection_tightens(self):
        o=Ticket(1,1,'A',self.today,after(self.today,1),self.today,90,[],100)
        o.index_in=100
        o.peak=105
        self.assertAlmostEqual(o.guard(),98.7)
        o.peak=111
        self.assertAlmostEqual(o.guard(),106.56)

    def test_missing_quotes(self):
        first=self.orders[0]
        missing=self.p.copy()
        missing.loc[first.due,first.picks[0]]=np.nan
        missing.loc[first.sold,first.picks[1]]=np.nan
        j,_,_,orders=replay(self.x,missing,self.f)
        self.assertNotIn(first.picks[0],orders[0].assets)
        self.assertEqual(orders[0].sold,after(first.sold,1))
        self.assertEqual(j.stale_quotes.sum(),1)

    def test_cash_and_numeraire(self):
        cash=100000.+self.fills.groupby('date').amount.sum().cumsum()
        self.assertTrue((self.j.cash>=0).all())
        np.testing.assert_allclose(cash,self.j.loc[pd.to_datetime(cash.index),'cash'])
        np.testing.assert_allclose(self.j.nav,self.j.cash+self.j.market)
        self.assertAlmostEqual(self.b.pnl.sum(),self.j.nav.iloc[-1]-100000.)
        self.assertEqual(self.b['items'].sum(),60)
        a=stats(self.j,self.orders,Rules())
        self.assertEqual((a['rounds'],a['finished'],a['wins']),(5,4,3))
        self.assertAlmostEqual(a['net'],.1106771224875)
        self.assertAlmostEqual(a['dd'],-.048183389912048)
        self.assertAlmostEqual(a['realized'],8688.7877325)
        # Cross-check each full exit or net liquidation valuation with raw quotes.
        for o in self.orders:
            end=o.sold or self.x.index[-1]
            for n,v in o.assets.items():
                cost=v['qty']*self.p.loc[o.due,n]*1.005
                net=v['qty']*self.p.loc[end,n]*.995*.975
                self.assertAlmostEqual(v['cost'],cost)
                self.assertAlmostEqual(v['proceeds'] or v['last']*v['qty']*.995*.975,net)

    def test_report_pauses_stale_actions(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_report(self.root,tmp,self.today)
            payload=json.loads((Path(tmp)/'summary.json').read_text(encoding='utf8'))
            self.assertFalse(payload['fresh'])
            self.assertEqual(payload['pending'],[])
            self.assertEqual(payload['last_intent'],'暂停新指令')


if __name__=='__main__':
    unittest.main()
