import React from 'react';
import { Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowLeft, ArrowRight, FileText } from 'lucide-react';
import { HeaderNav } from '../../components/HeaderNav';
import { FooterNav } from '../../components/FooterNav';
import {
  AgreementBlock,
  VENDOR_AGREEMENT,
} from '../../content/vendorAgreement';
import {
  VendorRole,
  clearVendorAgreementAcceptance,
  isVendorRole,
  saveVendorAgreementAcceptance,
} from '../../utils/vendorAgreementAcceptance';

const YALE = '#0D3B66';
const CHIFFON = '#FFF36D';
const TEAL = '#4C9DB0';
const INK = '#0B2430';
const BORDER = 'rgba(13, 59, 102, 0.14)';

const manrope = "'Manrope', sans-serif";
const inter = "'Inter', sans-serif";

/** Renders `**bold**` and `*italic*` highlighting without touching ___ blanks. */
const RichText: React.FC<{ text: string }> = ({ text }) => {
  const parts = text.split(/(\*\*[^*]+\*\*|\*[^*]+\*)/g);
  return (
    <>
      {parts.map((part, index) => {
        if (part.startsWith('**') && part.endsWith('**')) {
          return <strong key={index}>{part.slice(2, -2)}</strong>;
        }
        if (part.startsWith('*') && part.endsWith('*') && part.length > 2) {
          return <em key={index}>{part.slice(1, -1)}</em>;
        }
        return <React.Fragment key={index}>{part}</React.Fragment>;
      })}
    </>
  );
};

const BlockRenderer: React.FC<{ block: AgreementBlock }> = ({ block }) => {
  if (block.kind === 'list') {
    const listStyle: React.CSSProperties = {
      margin: '0.35rem 0 0.85rem',
      paddingLeft: block.indent ? `${1.35 + block.indent * 1.35}rem` : '1.35rem',
      color: YALE,
      fontSize: '0.9rem',
      lineHeight: 1.75,
      display: 'flex',
      flexDirection: 'column',
      gap: '0.35rem',
    };
    if (block.ordered) {
      return (
        <ol start={block.start} style={listStyle}>
          {block.items.map((item) => (
            <li key={item}>
              <RichText text={item} />
            </li>
          ))}
        </ol>
      );
    }
    return (
      <ul style={listStyle}>
        {block.items.map((item) => (
          <li key={item}>
            <RichText text={item} />
          </li>
        ))}
      </ul>
    );
  }

  return (
    <p
      style={{
        margin: '0 0 0.7rem',
        color: YALE,
        fontSize: '0.9rem',
        lineHeight: 1.75,
      }}
    >
      <RichText text={block.text} />
    </p>
  );
};

const VendorAgreementPage: React.FC = () => {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const roleParam = searchParams.get('role');
  const role: VendorRole | null = isVendorRole(roleParam) ? roleParam : null;

  const [readAccepted, setReadAccepted] = React.useState(false);
  const [authorisedAccepted, setAuthorisedAccepted] = React.useState(false);
  const canContinue = readAccepted && authorisedAccepted;

  const handleBack = () => {
    clearVendorAgreementAcceptance();
    navigate('/choose-role');
  };

  const handleAccept = () => {
    if (!role || !canContinue) return;
    saveVendorAgreementAcceptance(role);
    navigate(`/register?role=${role}`);
  };

  if (!role) {
    return <Navigate to="/choose-role" replace />;
  }

  return (
    <div
      style={{
        minHeight: '100vh',
        display: 'flex',
        flexDirection: 'column',
        backgroundColor: CHIFFON,
        backgroundImage:
          'radial-gradient(circle at 0% 0%, rgba(13,59,102,0.06) 0%, transparent 48%), radial-gradient(circle at 100% 100%, rgba(76,157,176,0.12) 0%, transparent 50%)',
        color: INK,
        fontFamily: inter,
      }}
    >
      <HeaderNav glass />

      <main
        style={{
          flex: 1,
          width: '100%',
          maxWidth: 1040,
          margin: '0 auto',
          padding: 'clamp(6rem, 10vw, 8rem) clamp(1rem, 4vw, 2rem) 3.5rem',
        }}
      >
        <button
          type="button"
          onClick={handleBack}
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 8,
            marginBottom: '1.1rem',
            padding: '8px 0',
            border: 'none',
            background: 'transparent',
            color: YALE,
            fontFamily: inter,
            fontSize: '0.85rem',
            fontWeight: 700,
            cursor: 'pointer',
          }}
        >
          <ArrowLeft size={16} aria-hidden="true" />
          Back
        </button>

        <div
          style={{
            background: '#FFFFFF',
            border: `1px solid ${BORDER}`,
            borderRadius: 24,
            boxShadow: '0 24px 60px rgba(13, 59, 102, 0.15)',
            overflow: 'hidden',
          }}
        >
          <div
            style={{
              padding: 'clamp(1.35rem, 4vw, 2.5rem)',
              borderBottom: `1px solid ${BORDER}`,
            }}
          >
            <div
              style={{
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'flex-start',
                justifyContent: 'space-between',
                gap: '1rem',
                marginBottom: '0.85rem',
              }}
            >
              <div>
                <div
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 8,
                    fontSize: '0.66rem',
                    fontWeight: 700,
                    letterSpacing: '0.18em',
                    textTransform: 'uppercase',
                    color: TEAL,
                    marginBottom: '0.5rem',
                  }}
                >
                  <FileText size={15} aria-hidden="true" />
                  {VENDOR_AGREEMENT.eyebrow}
                </div>
                <h1
                  style={{
                    fontFamily: manrope,
                    fontSize: 'clamp(1.75rem, 4vw, 2.5rem)',
                    fontWeight: 800,
                    letterSpacing: '-0.03em',
                    lineHeight: 1.1,
                    color: YALE,
                    margin: 0,
                  }}
                >
                  {VENDOR_AGREEMENT.title}
                </h1>
              </div>
            </div>
          </div>

          <div
            aria-label="Vendor Agreement text"
            tabIndex={0}
            style={{
              maxHeight: 'min(54vh, 620px)',
              overflowY: 'auto',
              padding: 'clamp(1.35rem, 4vw, 2.5rem)',
              background: '#FFFFFF',
              outlineOffset: -3,
            }}
          >
            {VENDOR_AGREEMENT.sections.map((section) => (
              <div key={section.eyebrow} style={{ marginBottom: '0.5rem' }}>
                {section.heading && (
                  <div
                    style={{
                      marginTop: '1.75rem',
                      marginBottom: '0.4rem',
                      paddingTop: '1.25rem',
                      borderTop: `1px solid ${BORDER}`,
                    }}
                  >
                    <div
                      style={{
                        fontSize: '0.66rem',
                        fontWeight: 700,
                        letterSpacing: '0.16em',
                        textTransform: 'uppercase',
                        color: TEAL,
                        marginBottom: '0.3rem',
                      }}
                    >
                      {section.eyebrow}
                    </div>
                    <h2
                      style={{
                        fontFamily: manrope,
                        fontSize: '1.2rem',
                        fontWeight: 800,
                        letterSpacing: '-0.01em',
                        lineHeight: 1.25,
                        color: YALE,
                        margin: 0,
                      }}
                    >
                      {section.heading}
                    </h2>
                  </div>
                )}
                {section.blocks?.map((block, index) => (
                  <BlockRenderer key={`section-${section.eyebrow}-${index}`} block={block} />
                ))}
                {section.clauses.map((clause) => (
                  <section key={clause.number} style={{ marginBottom: '1.5rem' }}>
                    <h3
                      style={{
                        display: 'flex',
                        alignItems: 'baseline',
                        gap: '0.5rem',
                        fontFamily: manrope,
                        fontSize: '0.98rem',
                        fontWeight: 800,
                        letterSpacing: '0.01em',
                        lineHeight: 1.4,
                        color: YALE,
                        margin: '1.25rem 0 0.7rem',
                      }}
                    >
                      <span style={{ flexShrink: 0 }}>{clause.number}.</span>
                      <span>{clause.heading}</span>
                    </h3>
                    {clause.blocks.map((block, index) => (
                      <BlockRenderer key={`clause-${clause.number}-${index}`} block={block} />
                    ))}
                  </section>
                ))}
              </div>
            ))}
          </div>

          <div
            style={{
              padding: 'clamp(1.25rem, 3.5vw, 1.75rem) clamp(1.35rem, 4vw, 2.5rem)',
              borderTop: `1px solid ${BORDER}`,
              background: '#F8FAFC',
            }}
          >
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.85rem' }}>
              <label
                style={{
                  display: 'flex',
                  alignItems: 'flex-start',
                  gap: '0.7rem',
                  cursor: 'pointer',
                  fontSize: '0.86rem',
                  lineHeight: 1.55,
                  color: INK,
                }}
              >
                <input
                  type="checkbox"
                  checked={readAccepted}
                  onChange={(event) => setReadAccepted(event.target.checked)}
                  style={{
                    marginTop: 3,
                    width: 17,
                    height: 17,
                    accentColor: YALE,
                    flexShrink: 0,
                    cursor: 'pointer',
                  }}
                />
                <span>{VENDOR_AGREEMENT.declarations[0]}</span>
              </label>

              <label
                style={{
                  display: 'flex',
                  alignItems: 'flex-start',
                  gap: '0.7rem',
                  cursor: 'pointer',
                  fontSize: '0.86rem',
                  lineHeight: 1.55,
                  color: INK,
                }}
              >
                <input
                  type="checkbox"
                  checked={authorisedAccepted}
                  onChange={(event) => setAuthorisedAccepted(event.target.checked)}
                  style={{
                    marginTop: 3,
                    width: 17,
                    height: 17,
                    accentColor: YALE,
                    flexShrink: 0,
                    cursor: 'pointer',
                  }}
                />
                <span>{VENDOR_AGREEMENT.declarations[1]}</span>
              </label>
            </div>

            <div
              style={{
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '0.85rem',
                marginTop: '1.35rem',
              }}
            >
              <button
                type="button"
                onClick={handleBack}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 8,
                  padding: '0.85rem 1.25rem',
                  borderRadius: 12,
                  border: `1px solid rgba(13, 59, 102, 0.28)`,
                  background: '#FFFFFF',
                  color: YALE,
                  fontFamily: inter,
                  fontSize: '0.88rem',
                  fontWeight: 700,
                  cursor: 'pointer',
                }}
              >
                <ArrowLeft size={16} aria-hidden="true" />
                Back
              </button>

              <button
                type="button"
                onClick={handleAccept}
                disabled={!canContinue}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 8,
                  minWidth: 200,
                  padding: '0.9rem 1.5rem',
                  borderRadius: 12,
                  border: 'none',
                  background: canContinue ? YALE : '#9AAFC2',
                  color: canContinue ? CHIFFON : '#FFFFFF',
                  fontFamily: manrope,
                  fontSize: '0.92rem',
                  fontWeight: 800,
                  cursor: canContinue ? 'pointer' : 'not-allowed',
                  boxShadow: canContinue ? '0 10px 24px rgba(13, 59, 102, 0.24)' : 'none',
                  transition: 'background-color 0.2s ease, box-shadow 0.2s ease',
                }}
              >
                Accept &amp; Continue
                <ArrowRight size={16} aria-hidden="true" />
              </button>
            </div>
          </div>
        </div>

      </main>

      <FooterNav />
    </div>
  );
};

export default VendorAgreementPage;
