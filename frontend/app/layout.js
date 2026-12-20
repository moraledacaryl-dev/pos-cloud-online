import './globals.css';
import './mobile-accessibility.css';
import './pass12-runtime.css';
import './pass13-accessibility.css';
import './hidden-oasis-theme.css';
import './final-polish.css';
import './pos-identity.css';
import './pos-order-workspace.css';
import { connection } from 'next/server';
import TrainingFrame from '../components/training/TrainingFrame';

export const metadata = { title: 'POS Cloud' };

export default async function RootLayout({ children }) {
  await connection();

  return (
    <html lang="en">
      <body>
        <TrainingFrame>{children}</TrainingFrame>
      </body>
    </html>
  );
}
